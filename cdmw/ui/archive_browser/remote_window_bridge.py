"""Window-facing integration for the standalone archive catalogue."""

from __future__ import annotations

from cdmw.domain.archives.item_sets import MAX_SET_FILES, SCENE_LABEL, SceneScope

from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Iterable

from PySide6.QtCore import QItemSelectionModel, QModelIndex, QObject, QTimer, Signal

from cdmw.domain.archives.catalogue import (
    ArchiveChildrenResult,
    ArchiveDurableIdentity,
    ArchiveEntryDto,
    ArchiveFacetsResult,
    ArchiveQueryHandle,
    ArchiveQuery,
    ArchiveSessionHandle,
    ArchiveViewMode,
)
from cdmw.domain.archives.catalogue_operations import ArchiveExportSelectionKind
from cdmw.domain.archives.constants import ARCHIVE_MESH_EXTENSIONS
from cdmw.services.archive_catalogue_service import ArchiveCatalogueService
from cdmw.services.settings_service import read_ignored_archive_folders
from cdmw.domain.archives.filters import archive_browser_sort_is_active
from cdmw.models import ArchiveEntry
from cdmw.ui.archive_browser.remote_controller import ArchiveRemoteCatalogueController
from cdmw.ui.archive_browser.remote_model import RemoteArchiveBrowserModel
from cdmw.ui.archive_browser.remote_preview_dependencies import (
    ArchivePreviewDependencySet,
    ArchiveRemotePreviewDependencyProvider,
)
from cdmw.ui.archive_browser.remote_query import archive_query_from_browser_state
from cdmw.ui.archive_browser.item_set_preview import ItemSetScopeResolver
from cdmw.domain.archives.item_sets import worn_set_members
from cdmw.ui.archive_browser.remote_window_identity import (
    base_index_identity_key as _base_index_identity_key,
    dto_identity_key as _dto_identity_key,
    legacy_identity_key as _legacy_identity_key,
    normalize_archive_remote_path,
    structure_sort_key as _structure_sort_key,
    workflow_path as _workflow_path,
)


MAX_REMOTE_EXPORT_ENTRY_IDS = 4096
_SESSION_RECOVERY_FAILURES = frozenset(
    {
        "open",
        "open_archive",
        "query",
        "create_query",
        "stage_page",
        "stage_children",
        "stage_facets",
        "fetch_page",
        "fetch_children",
        "facets",
        "publish",
        "worker_recovery",
    }
)




@dataclass(frozen=True, slots=True)
class ArchiveRemoteExportSelection:
    selection_kind: ArchiveExportSelectionKind
    requested_count: int
    entry_ids: tuple[int, ...] = ()
    query_id: str | None = None
    folder_path: str | None = None
    family_entry_id: int | None = None
    all_dds: bool = False
    workflow_paths: tuple[str, ...] = ()
    dds_count: int = 0
    extensions: tuple[str, ...] = ()
    include_package_root: bool = True


class ArchiveRemoteWindowBridge(QObject):
    """Adapt remote catalogue lifecycle signals to the existing window shell."""

    previewDependenciesReady = Signal(int, object)
    previewDependenciesFailed = Signal(int, str)
    backendFailed = Signal(str, object)

    def __init__(self, window: object) -> None:
        super().__init__(window)  # type: ignore[arg-type]
        self._window = window
        self._active = True
        self._activate_tab_on_publish = False
        self._last_open_root = ""
        self._last_force_refresh = False
        self._failed_operation_kind = ""
        self._superseded_session_id: str | None = None
        self._structure_rows: dict[str, list[tuple[str, int]]] = {}
        self._structure_loaded: set[str] = set()
        self._structure_requests_enabled = False
        self._export_selection_error = ""
        self._progress_operation = ""
        self._item_scope_selection_generation: int | None = None
        self._item_scope_preferred_prefab_stems: tuple[str, ...] = ()
        self._item_scope_entry_ids: tuple[int, ...] = ()
        self.item_set_members: tuple[ArchiveEntryDto, ...] = ()
        self.item_set_active = False
        self.item_set_preview_requested = False
        self._item_set_previous_components: set[str] | None = None
        self._pending_item_set_query: ArchiveQuery | None = None
        #: The last set shown (Item Finder's, or one collected with Add to scene). It
        #: outlives a filter change or Clear Scope, so more files can be found and added.
        self._scene: SceneScope | None = None
        self._pending_scene: SceneScope | None = None
        #: The Scene panel's unticked parts, (path key, local part), kept across a re-apply.
        self._scene_hidden_parts: frozenset[tuple[str, int]] = frozenset()
        #: The catalogue row of the model the preview last asked for: the shown file.
        self._shown_dto: ArchiveEntryDto | None = None
        self._item_set_scope = ItemSetScopeResolver(window.archive.archive_catalogue_service, self)
        self._item_set_scope.ready.connect(self._item_set_scope_ready)
        self._item_set_scope.failed.connect(self._item_set_scope_failed)
        window.destroyed.connect(self._item_set_scope.cancel)
        self._model = RemoteArchiveBrowserModel(parent=self)
        self._controller = ArchiveRemoteCatalogueController(
            window.archive.archive_catalogue_service,
            self._model,
            parent=self,
        )
        self._preview_dependencies = ArchiveRemotePreviewDependencyProvider(
            window.archive.archive_catalogue_service, parent=self, allow_unreadable_textures=True)
        if self._preview_dependencies is not None:
            self._preview_dependencies.ready.connect(self.previewDependenciesReady.emit)
            self._preview_dependencies.failed.connect(self.previewDependenciesFailed.emit)
        self._controller.statusChanged.connect(self._handle_status)
        self._controller.progressChanged.connect(self._handle_progress)
        self._controller.queryPublished.connect(self._handle_query_published)
        self._controller.facetsReady.connect(self._handle_facets)
        self._controller.structureChildrenReady.connect(self._handle_structure_children)
        self._controller.selectionIndexReady.connect(self._restore_selection)
        self._controller.selectionUnavailable.connect(self._selection_unavailable)
        self._controller.requestFailed.connect(self._handle_failure)
        self._controller.actionsSafeChanged.connect(self._handle_actions_safe)
        window.archive.archive_tree.use_remote_model(self._model)

    @property
    def model(self) -> RemoteArchiveBrowserModel:
        return self._model

    @property
    def controller(self) -> ArchiveRemoteCatalogueController:
        return self._controller

    @property
    def current_session(self) -> ArchiveSessionHandle | None:
        return self._controller.current_session

    @property
    def displays_v2(self) -> bool:
        return True


    @property
    def structure_requests_ready(self) -> bool:
        return self._structure_requests_enabled

    @property
    def export_selection_error(self) -> str:
        return self._export_selection_error

    @property
    def last_force_refresh(self) -> bool:
        return self._last_force_refresh

    @property
    def last_activate_tab(self) -> bool:
        return self._activate_tab_on_publish

    def open_archive(
        self,
        package_root: Path | str,
        *,
        force_refresh: bool,
        activate_tab: bool,
    ) -> None:
        archive_owner = getattr(self._window, "archive", self._window)
        item_finder_warmup = getattr(
            archive_owner,
            "archive_item_finder_warmup_controller",
            None,
        )
        invalidate_item_finder = getattr(item_finder_warmup, "invalidate", None)
        if callable(invalidate_item_finder):
            invalidate_item_finder()
        character_finder_warmup = getattr(archive_owner, "archive_character_finder_warmup_controller", None)
        if character_finder_warmup is not None:
            character_finder_warmup.invalidate()
        current_session = self.current_session
        # Every open creates a fresh backend session, not only a forced Refresh, so
        # recording this only for Refresh meant an ordinary Scan -- or a root change --
        # left the previous session, its generation lease, mapped files and query cache
        # alive until backend shutdown. Publishing already skips the close when the
        # reopen handed back the same session id, so this is safe to record always.
        self._superseded_session_id = (
            current_session.session_id if current_session is not None else None
        )
        self.cancel_preview_dependencies(clear_snapshot=True)
        self._clear_item_set_scope()
        self._item_scope_preferred_prefab_stems = ()
        self._item_scope_entry_ids = ()
        self._scene = self._pending_scene = self._shown_dto = None
        self._scene_hidden_parts = frozenset()
        self._window.archive._clear_archive_failure_display()
        self._last_open_root = str(Path(package_root))
        self._last_force_refresh = bool(force_refresh)
        self._activate_tab_on_publish = bool(activate_tab)
        self._structure_requests_enabled = False
        self._structure_rows.clear()
        self._structure_loaded.clear()
        self._window.archive_structure_filter_children = {}
        self._window.archive_structure_filter_state = "warming"
        self._window._rebuild_archive_structure_filter_controls(defer_missing_children=True)
        state = self._window._capture_archive_filter_state()
        query = archive_query_from_browser_state("", state)
        self._begin_pending(
            "Refreshing archive catalogue..." if force_refresh else "Loading archive catalogue...",
            operation="open",
        )
        self._controller.open_archive(
            package_root,
            query=query,
            force_refresh=force_refresh,
            ignored_folders=read_ignored_archive_folders(getattr(self._window.shell, "settings", None)),
            use_default_ignored_folders=False,
            selection_identity=self.current_selection_identity(),
        )


    def retry_failed_operation(self) -> bool:
        if not self._active:
            return False
        kind = self._failed_operation_kind
        if kind in {"open", "open_archive", "query", "create_query", "publish"} or kind.startswith("stage_"):
            self._begin_pending("Retrying archive operation...", operation="retry")
        else:
            self._window.shell.set_status_message("Retrying archive operation...")
        return self._controller.retry_failed_operation()

    def cancel_pending_update(self) -> bool:
        if not bool(getattr(self._window, "archive_remote_query_pending", False)):
            return False
        self._clear_item_set_scope()
        self._controller.cancel_pending()
        self._clear_pending_progress()
        self._progress_operation = ""
        window = self._window
        window.archive.archive_remote_query_pending = False
        self._set_remote_operation_busy(False)
        window.archive._set_archive_warmup_overlay(False)
        window.archive._update_archive_filter_button_state()
        if self.current_session is None:
            message = "Archive catalogue loading cancelled."
            window.shell._set_archive_cache_health(
                "unknown",
                "Cache Status: Unknown. Loading the archive list was cancelled.",
                package_root=self._last_open_root,
            )
        else:
            message = "Archive refresh cancelled. The previous catalogue remains available."
            window.shell._set_archive_cache_health(
                "healthy",
                "Cache Status: Healthy. The previous archive list is still in use.",
                package_root=self.current_session.package_root,
            )
        window.archive._set_archive_load_progress(message, phase="Ready", percent=100)
        window.shell.set_status_message(message)
        window.shell.append_archive_log(message)
        return True





    def refresh_item_names(self, session_id: str) -> str:
        """Show item names that arrived after the loaded rows were fetched.

        Running the query again would mark unapplied filter edits as applied and
        disturb an Item Finder scope, so then only the loaded rows are refreshed.
        """
        archive = getattr(self._window, "archive", self._window)
        allow_requery = not (
            bool(getattr(archive, "archive_filters_dirty", False))
            or bool(getattr(archive, "archive_remote_query_pending", False))
            or self.item_set_active
            or self._item_scope_selection_generation is not None
        )
        return self._controller.refresh_item_names(str(session_id), allow_requery=allow_requery)

    def apply_current_query(self) -> None:
        self.cancel_preview_dependencies(clear_snapshot=True)
        self._clear_item_set_scope()
        self._item_scope_preferred_prefab_stems = ()
        self._item_scope_entry_ids = ()
        session = self._controller.current_session
        if session is None:
            package_root = str(self._window.archive_package_root_edit.text() or "").strip()
            if package_root:
                self.open_archive(package_root, force_refresh=False, activate_tab=True)
            return
        state = self._window._capture_archive_filter_state()
        query = archive_query_from_browser_state(session.session_id, state)
        self._begin_pending("Applying archive filters...", operation="query")
        self._controller.apply_query(
            query,
            selection_identity=self.current_selection_identity(),
        )

    def apply_entry_id_scope(
        self,
        entry_ids: Iterable[int],
        *,
        label: str,
        preferred_prefab_stems: Iterable[str] = (),
        worn_set: bool = False,
        kept_entry_ids: Iterable[int] = (),
        keep_ticks: bool = False,
    ) -> bool:
        """Show ``entry_ids`` as Browse's scope; with ``worn_set`` its models are one set.

        ``kept_entry_ids`` are models put in the set by hand, which the set keeps
        whatever their name (``worn_set_members``). ``keep_ticks`` keeps the Scene
        panel's unticked parts, for the same scene with a file more or less.
        """

        session = self._controller.current_session
        bounded_ids = tuple(dict.fromkeys(int(entry_id) for entry_id in entry_ids))[:MAX_REMOTE_EXPORT_ENTRY_IDS]
        if session is None or not bounded_ids:
            return False
        self.cancel_preview_dependencies(clear_snapshot=True)
        self._clear_item_set_scope()
        if keep_ticks:
            panel = getattr(self._window.archive, "archive_item_set_components", None)
            if panel is not None:
                panel.reset(keep_hidden=self._scene_hidden_parts)
        self._item_scope_entry_ids = bounded_ids
        self._item_scope_preferred_prefab_stems = tuple(
            dict.fromkeys(
                str(stem or "").replace("\\", "/").rsplit("/", 1)[-1].casefold()
                for stem in preferred_prefab_stems
                if str(stem or "").strip()
            )
        )[:32]
        window = self._window
        window.archive.archive_active_asset_catalog_scope = str(label or "Finder results")
        window.archive.archive_clear_asset_scope_button.setVisible(True)
        if hasattr(window.archive, "archive_scope_banner_label"):
            window.archive.archive_scope_banner_label.setText(
                f"Scope active: {window.archive.archive_active_asset_catalog_scope}. Clear Scope returns to normal archive filtering."
            )
            window.archive.archive_scope_banner_label.setVisible(True)
        query = ArchiveQuery(
            session_id=session.session_id,
            entry_ids=bounded_ids,
            view_mode=ArchiveViewMode.FLAT,
        )
        self._begin_pending(f"Applying {label} scope...", operation="query")
        if worn_set:
            self._pending_item_set_query = query
            kept = {int(entry_id) for entry_id in kept_entry_ids}
            self._pending_scene = SceneScope(
                bounded_ids, (), str(label or SCENE_LABEL), self._item_scope_preferred_prefab_stems,
                tuple(entry_id for entry_id in bounded_ids if entry_id in kept), session.session_id,
            )
            return self._item_set_scope.request(session.session_id, bounded_ids, self._controller.generation,
                                                self._item_scope_preferred_prefab_stems)
        self._item_scope_selection_generation = self._controller.apply_query(
            query,
            selection_identity=None,
        )
        return True

    def _clear_item_set_scope(self) -> None:
        self._item_set_scope.cancel()
        panel = getattr(self._window.archive, "archive_item_set_components", None)
        if self.item_set_active and panel is not None and getattr(panel, "active", False):
            self._scene_hidden_parts = frozenset(getattr(panel, "hidden_part_keys", ()))
        if self.item_set_members:
            from cdmw.ui.archive_browser.preview_d3d11_parts import ArchivePreviewD3D11PartsMixin

            primary = ArchiveCatalogueService.compatibility_entry(self.item_set_members[0])
            key = ArchivePreviewD3D11PartsMixin._archive_d3d11_prefab_entry_key(primary)
            selections = getattr(self._window.archive, "archive_d3d11_prefab_component_selections", {})
            if self._item_set_previous_components is None:
                selections.pop(key, None)
            else:
                selections[key] = self._item_set_previous_components
        # A single file's part list belongs to the file shown: opening the same file again
        # brings no new preview, and nothing would list its parts again.
        was_set = bool(self.item_set_members)
        self._item_set_previous_components = None
        self._pending_item_set_query = None
        self._pending_scene = None
        self.item_set_members = ()
        self.item_set_active = False
        self.item_set_preview_requested = False
        if was_set:
            self._window.archive._archive_item_set_visibility_active = False
            if panel is not None:
                panel.reset()

    def _item_set_scope_ready(self, session_id: str, entries: object, prefab_models: object = ()) -> None:
        query, self._pending_item_set_query = self._pending_item_set_query, None
        scene, self._pending_scene = self._pending_scene, None
        if (query is None or self.current_session is None or self.current_session.session_id != session_id
                or getattr(self._window.shell, "_shutting_down", False)):
            return
        # The item's own prefab names one wearer's pieces; its scope holds every wearer's.
        members = worn_set_members(tuple(entries), tuple(prefab_models or ()),
                                   scene.kept_ids if scene is not None else ())
        if len(members) > MAX_SET_FILES:
            self._handle_failure("item_set_scope", "A set preview supports at most 32 additional model files.")
            return
        if scene is not None:
            self._scene = replace(scene, model_ids=tuple(member.entry_id for member in members))
            self._scene_hidden_parts = frozenset()
        self.item_set_members = members
        self.item_set_active = len(members) > 1
        if members:
            from cdmw.ui.archive_browser.preview_d3d11_parts import ArchivePreviewD3D11PartsMixin

            primary = ArchiveCatalogueService.compatibility_entry(members[0])
            key = ArchivePreviewD3D11PartsMixin._archive_d3d11_prefab_entry_key(primary)
            selections = getattr(self._window.archive, "archive_d3d11_prefab_component_selections", None)
            if not isinstance(selections, dict):
                selections = {}
                self._window.archive.archive_d3d11_prefab_component_selections = selections
            self._item_set_previous_components = set(selections[key]) if key in selections else None
            selections[key] = {entry.path.replace("\\", "/").casefold() for entry in members[1:]}
        self._item_scope_selection_generation = self._controller.apply_query(
            query, selection_identity=members[0].identity if members else None,
        )

    def _item_set_scope_failed(self, message: str) -> None:
        if self._pending_item_set_query is None or getattr(self._window.shell, "_shutting_down", False):
            return
        self._pending_item_set_query = None
        self._pending_scene = None  # the scene shown before stays the one Add to scene extends
        self._handle_failure("item_set_scope", message)

    @property
    def item_scope_preferred_prefab_stems(self) -> tuple[str, ...]:
        """The scoped item's prefab stems, which pick each model's material variant."""
        return self._item_scope_preferred_prefab_stems

    @property
    def item_scope_entry_ids(self) -> tuple[int, ...]:
        return self._item_scope_entry_ids

    # ----- Add to scene / Remove from scene ---------------------------------------
    @property
    def scene(self) -> SceneScope | None:
        """The scene Add to scene extends: the set shown, or the last one before a search."""

        session = self.current_session
        scene = self._scene
        if session is None or scene is None or scene.session_id != session.session_id:
            return None
        return scene

    def _scene_base(self, dto: ArchiveEntryDto | None = None) -> SceneScope:
        """The files Add to scene adds ``dto`` to.

        The set shown, else the scene a search left (a filter change or Clear Scope
        keeps it), else the model shown on its own. Add to scene on the model shown
        on its own starts a scene of that one model, which a search keeps, so the
        next model can be searched for and added. A one-model Item Finder set gives
        way to another model shown since.
        """

        scene = self.scene
        session = self.current_session
        shown = self._shown_dto
        if shown is not None and (session is None or shown.session_id != session.session_id
                                  or shown.extension.casefold() != ".pac"):
            shown = None
        if scene is not None and (self.item_set_active or len(scene.model_ids) > 1 or scene.kept_ids
                                  or shown is None or shown.entry_id in scene.model_ids):
            return scene
        empty = SceneScope((), session_id=session.session_id if session is not None else "")
        if shown is None:
            return empty
        stems = self._item_scope_preferred_prefab_stems if shown.entry_id in self._item_scope_entry_ids else ()
        if dto is not None and dto.entry_id == shown.entry_id:
            return replace(empty, prefab_stems=stems)  # a scene of the model shown, to search on from
        return SceneScope.of_file(shown.entry_id, session_id=shown.session_id, prefab_stems=stems)

    def _current_dto(self) -> ArchiveEntryDto | None:
        return self._model.entry_for_index(self._window.archive_tree.currentIndex())

    def scene_add_reason(self, dto: ArchiveEntryDto | None = None) -> str:
        """Why the selected file cannot be added to the scene, or ""."""

        dto = dto if dto is not None else self._current_dto()
        if self.current_session is None or dto is None:
            return "Select an archive file first."
        if self._pending_item_set_query is not None:
            return "Wait for the scene to finish loading."
        return self._scene_base(dto).add_reason(dto.entry_id, dto.extension)

    def scene_file_count(self, dto: ArchiveEntryDto | None = None) -> int:
        """How many models the scene the selected file would join holds now."""

        return len(self._scene_base(dto if dto is not None else self._current_dto()).model_ids)

    def add_to_scene(self, dto: ArchiveEntryDto | None = None) -> bool:
        """Show the scene's files and the selected one as one set (Add to scene)."""

        dto = dto if dto is not None else self._current_dto()
        if dto is None or self.scene_add_reason(dto):
            return False
        scene = self._scene_base(dto).adding(dto.entry_id)
        return self.apply_entry_id_scope(scene.entry_ids, label=scene.label,
                                         preferred_prefab_stems=scene.prefab_stems, worn_set=True,
                                         kept_entry_ids=scene.kept_ids, keep_ticks=True)

    def clear_scene(self) -> None:
        """Forget the scene (Clear Scope): the next Add to scene starts from the model shown."""

        self._scene = None
        self._scene_hidden_parts = frozenset()

    def scene_removable_paths(self) -> tuple[str, ...]:
        """The shown set's files Remove from scene can take out: all of them, while two or more."""

        if not self.item_set_active or self.scene is None:
            return ()
        return tuple(member.path for member in self.item_set_members)

    def remove_from_scene(self, path: str) -> bool:
        """The scene without one file; one model left is a single-file preview."""

        key = str(path or "").replace("\\", "/").strip().strip("/").casefold()
        scene = self.scene
        member = next((member for member in self.item_set_members
                       if member.path.replace("\\", "/").strip("/").casefold() == key), None)
        if scene is None or member is None or not self.item_set_active:
            return False
        scene = scene.removing(member.entry_id)
        if not scene.entry_ids:
            return False
        return self.apply_entry_id_scope(scene.entry_ids, label=scene.label,
                                         preferred_prefab_stems=scene.prefab_stems, worn_set=True,
                                         kept_entry_ids=scene.kept_ids, keep_ticks=True)

    def item_set_contains(self, entry: ArchiveEntry | None) -> bool:
        return bool(self.item_set_active and entry is not None and any(
            _legacy_identity_key(entry) == _dto_identity_key(member) for member in self.item_set_members
        ))

    def preview_entry_for(self, entry: ArchiveEntry | None) -> ArchiveEntry | None:
        if not self.item_set_contains(entry):
            return entry
        primary = ArchiveCatalogueService.compatibility_entry(self.item_set_members[0])
        prepared = self.prepared_dependencies_for(primary)
        if prepared is not None:
            return next((candidate for candidate in prepared.entries if candidate.identity == primary.identity), primary)
        return primary

    def current_preview_entry(self) -> ArchiveEntry | None:
        return self.preview_entry_for(self.current_compatibility_entry())

    def keep_item_set_preview(self, entry: ArchiveEntry) -> bool:
        """Keep the resident/pending set while the file row retains action authority."""
        if not self.item_set_preview_requested or not self.item_set_contains(entry):
            return False
        preview = getattr(self._window.archive, "archive_preview_request_entry", None)
        if preview is None or _legacy_identity_key(preview) != _dto_identity_key(self.item_set_members[0]):
            return False
        panel = getattr(self._window.archive, "archive_item_set_components", None)
        if panel is not None and panel.active:
            panel.highlight_path(entry.path)
        return True

    def _preview_dto_for(self, entry: ArchiveEntry) -> ArchiveEntryDto | None:
        if self.item_set_contains(entry):
            return self.item_set_members[0]
        return self._model.entry_for_index(self._window.archive_tree.currentIndex())

    def preview_only_current_file(self) -> None:
        entry = self.current_compatibility_entry()
        if entry is None:
            return
        self._clear_item_set_scope()
        self._scene = None  # a new scene starts from this file
        from cdmw.ui.archive_browser.preview_d3d11_parts import ArchivePreviewD3D11PartsMixin

        key = ArchivePreviewD3D11PartsMixin._archive_d3d11_prefab_entry_key(entry)
        getattr(self._window.archive, "archive_d3d11_prefab_component_selections", {}).pop(key, None)
        self._window.archive._render_archive_preview(entry, force=True)

    def current_selection_identity(self) -> ArchiveDurableIdentity | None:
        dto = self._model.entry_for_index(self._window.archive_tree.currentIndex())
        return None if dto is None else dto.identity

    def current_compatibility_entry(self) -> ArchiveEntry | None:
        index = self._window.archive_tree.currentIndex()
        entry = self._controller.compatibility_entry_for_index(index)
        if entry is None:
            if index.isValid():
                self._model.request_visible_rows(index.row(), index.row())
            return None
        dependencies = self.prepared_dependencies_for(entry)
        if dependencies is not None:
            return next((candidate for candidate in dependencies.entries if candidate.identity == entry.identity), entry)
        return entry

    def request_preview_dependencies(self, ui_request_id: int, entry: ArchiveEntry) -> bool:
        provider = self._preview_dependencies
        dto = self._preview_dto_for(entry)
        if dto is not None and _legacy_identity_key(entry) == _dto_identity_key(dto):
            self._shown_dto = dto
        if provider is None or dto is None or _legacy_identity_key(entry) != _dto_identity_key(dto):
            return False
        enabled_getter = getattr(self._window.archive, "_archive_d3d11_enabled_prefab_component_paths", None)
        enabled_prefab_component_paths = tuple(enabled_getter(entry)) if callable(enabled_getter) else ()
        return provider.request(
            dto,
            ui_request_id=int(ui_request_id),
            preferred_prefab_stems=self._item_scope_preferred_prefab_stems,
            scope_entry_ids=self._item_scope_entry_ids,
            component_entries=self.item_set_members[1:] if self.item_set_contains(entry) else (),
            enabled_prefab_component_paths=enabled_prefab_component_paths,
            reuse_prepared=bool(
                getattr(self._window.archive, "_archive_texture_request_loading", False)
                and int(getattr(self._window.archive, "_archive_texture_request_id", 0) or 0)
                == int(ui_request_id)
            ),
        )

    def preview_dependencies_for(
        self,
        ui_request_id: int,
        entry: ArchiveEntry,
    ) -> ArchivePreviewDependencySet | None:
        provider = self._preview_dependencies
        dto = self._preview_dto_for(entry)
        if provider is None or dto is None or _legacy_identity_key(entry) != _dto_identity_key(dto):
            return None
        return provider.snapshot_for(int(ui_request_id), dto.entry_id)

    def prepared_dependencies_for(
        self,
        entry: ArchiveEntry,
    ) -> ArchivePreviewDependencySet | None:
        provider = self._preview_dependencies
        if provider is None:
            return None
        return provider.snapshot_for_entry(entry)

    def pin_prepared_dependencies_for(self, entry: ArchiveEntry | None) -> bool:
        provider = self._preview_dependencies
        if provider is None:
            return False
        return bool(provider.pin_entry(entry))

    def preview_dependencies_pending_for(self, ui_request_id: int) -> bool:
        provider = self._preview_dependencies
        return provider is not None and provider.pending_ui_request_id == int(ui_request_id)

    def cancel_preview_dependencies(self, *, clear_snapshot: bool = False) -> None:
        if getattr(self._window.shell, "_shutting_down", False):
            self._clear_item_set_scope()
        if self._preview_dependencies is not None:
            self._preview_dependencies.cancel(clear_snapshot=clear_snapshot)

    def compatibility_entry_for_index(self, index: QModelIndex) -> ArchiveEntry | None:
        return self._controller.compatibility_entry_for_index(index)

    def selected_compatibility_entries(self, *, limit: int = 512) -> list[ArchiveEntry]:
        selection_model = self._window.archive_tree.selectionModel()
        if selection_model is None:
            return []
        entries: list[ArchiveEntry] = []
        seen: set[int] = set()
        for index in selection_model.selectedRows(0):
            dto = self._model.entry_for_index(index)
            if dto is None or dto.entry_id in seen:
                continue
            entries.append(self._window.archive_catalogue_service.compatibility_entry(dto))
            seen.add(dto.entry_id)
            if len(entries) >= max(1, int(limit)):
                break
        return entries

    def selected_export_selection(self) -> ArchiveRemoteExportSelection | None:
        self._export_selection_error = ""
        selection_model = self._window.archive_tree.selectionModel()
        if selection_model is None:
            return None
        selected_row_count = sum(
            selected_range.bottom() - selected_range.top() + 1
            for selected_range in selection_model.selection()
        )
        if selected_row_count > MAX_REMOTE_EXPORT_ENTRY_IDS:
            self._export_selection_error = (
                f"Select at most {MAX_REMOTE_EXPORT_ENTRY_IDS:,} individual files, or use Extract Filtered for a larger set."
            )
            return None
        rows = selection_model.selectedRows(0)
        if not rows:
            return None
        entries = [self._model.entry_for_index(index) for index in rows]
        if all(entry is not None for entry in entries):
            entry_ids = tuple(dict.fromkeys(entry.entry_id for entry in entries if entry is not None))
            return ArchiveRemoteExportSelection(
                ArchiveExportSelectionKind.ENTRY_IDS,
                len(entry_ids),
                entry_ids=entry_ids,
                all_dds=bool(entries) and all(entry is not None and entry.extension == ".dds" for entry in entries),
                workflow_paths=tuple(_workflow_path(entry) for entry in entries if entry is not None),
                dds_count=sum(entry is not None and entry.extension == ".dds" for entry in entries),
            )
        if len(rows) != 1:
            return None
        node = self._model.node_from_index(rows[0])
        if node is None or node.kind != "folder" or not node.path:
            return None
        return ArchiveRemoteExportSelection(
            ArchiveExportSelectionKind.FOLDER,
            max(0, int(node.match_count)),
            query_id=self._model.query_handle.query_id if self._model.query_handle is not None else None,
            folder_path=node.path,
            # Folder nodes are built on entry paths, so the export has to match and lay
            # out in that namespace too, not the package-root one.
            include_package_root=False,
        )

    def filtered_export_selection(self) -> ArchiveRemoteExportSelection | None:
        handle = self._model.query_handle
        query = self._controller.current_query
        if handle is None or query is None:
            return None
        normalized_extensions = {
            value if value.startswith(".") else f".{value}"
            for value in (extension.strip().casefold() for extension in query.extensions)
            if value
        }
        return ArchiveRemoteExportSelection(
            ArchiveExportSelectionKind.QUERY,
            handle.total_matches,
            query_id=handle.query_id,
            all_dds=normalized_extensions == {".dds"},
            dds_count=handle.total_matches if normalized_extensions == {".dds"} else 0,
        )

    def current_family_export_selection(self) -> ArchiveRemoteExportSelection | None:
        entry = self._model.entry_for_index(self._window.archive_tree.currentIndex())
        if entry is None:
            return None
        return ArchiveRemoteExportSelection(
            ArchiveExportSelectionKind.FAMILY,
            1,
            family_entry_id=entry.entry_id,
            all_dds=entry.extension == ".dds",
            include_package_root=False,
        )

    def current_entry_export_selection(self) -> ArchiveRemoteExportSelection | None:
        entry = self._model.entry_for_index(self._window.archive_tree.currentIndex())
        if entry is None:
            return None
        return ArchiveRemoteExportSelection(
            ArchiveExportSelectionKind.ENTRY_IDS,
            1,
            entry_ids=(entry.entry_id,),
            all_dds=entry.extension == ".dds",
            workflow_paths=(_workflow_path(entry),),
            dds_count=1 if entry.extension == ".dds" else 0,
        )

    def request_structure_children(self, parent_path: str = "") -> None:
        if not self.structure_requests_ready or self._controller.current_session is None:
            return
        parent = normalize_archive_remote_path(parent_path)
        if parent in self._structure_loaded:
            return
        self._window.archive_structure_filter_state = "warming"
        self._controller.request_structure_children(parent)

    def _begin_pending(self, text: str, *, operation: str) -> None:
        self._window.archive._clear_archive_failure_display()
        window = self._window
        picker = window.archive.archive_extension_picker_dialog
        if picker is not None:
            picker.reject()
        self._clear_pending_progress()
        reset_progress = getattr(window.archive, "_reset_archive_load_progress", None)
        if callable(reset_progress):
            reset_progress()
        self._progress_operation = str(operation or "").strip().lower()
        window.archive.archive_remote_query_pending = True
        window.archive._update_archive_filter_button_state()
        window.archive._set_archive_load_progress(
            text,
            phase="Filtering" if self._progress_operation == "query" else "Preparing",
            percent=1,
            allow_decrease=True,
        )
        window.archive._set_archive_warmup_overlay(
            True,
            "Preparing Browse Archives",
            "Checking the saved archive list and showing the first files.",
        )
        window.shell.set_status_message(text)
        window.shell.append_archive_log(text)
        self._set_remote_operation_busy(True)

    def _clear_pending_progress(self) -> None:
        timer = getattr(self._window, "_archive_scan_progress_timer", None)
        stop = getattr(timer, "stop", None)
        if callable(stop):
            stop()
        if hasattr(self._window, "_archive_scan_progress_pending"):
            self._window._archive_scan_progress_pending = None

    def set_update_busy(self, busy: bool) -> None:
        """Show a catalogue update as running (Refresh reads Cancel) or finished."""

        self._set_remote_operation_busy(busy)

    def _set_remote_operation_busy(self, busy: bool) -> None:
        """Gate only controls that can start a conflicting catalogue generation."""

        window = self._window
        for name in (
            "archive_package_root_edit",
            "archive_package_root_browse_button",
            "archive_package_root_detect_button",
            "archive_scan_button",
        ):
            widget = getattr(window, name, None)
            setter = getattr(widget, "setEnabled", None)
            if callable(setter):
                setter(not busy)
        refresh_button = getattr(window.archive, "archive_refresh_scan_button", None)
        if refresh_button is not None:
            try:
                refresh_button.setText("Cancel" if busy else "Refresh")
                refresh_button.setToolTip(
                    "Cancel the in-progress archive catalogue update and keep the previous view."
                    if busy
                    else "Ignore the archive cache and rebuild it from the .pamt files."
                )
                refresh_button.setEnabled(True)
            except RuntimeError:
                pass

    def _handle_status(self, message: str) -> None:
        self._window.shell.set_status_message(message)

    def _handle_progress(self, kind: str, update: object) -> None:
        current = int(getattr(update, "completed", 0) or 0)
        total = int(getattr(update, "total", 0) or 0)
        phase = str(getattr(update, "phase", kind) or kind).strip()
        current_item = str(getattr(update, "current_item", "") or "").strip()
        detail = phase.replace("_", " ").strip().capitalize() or str(kind or "Working")
        if self._progress_operation == "query" and phase.casefold().startswith("query_"):
            detail = f"Filter {detail.casefold()}"
        if current_item:
            detail = f"{detail}: {current_item}"
        self._window._handle_archive_scan_progress(current, total, detail)

    def _handle_query_published(self, handle: ArchiveQueryHandle) -> None:
        self._clear_pending_progress()
        self._progress_operation = ""
        window = self._window
        window.archive._clear_archive_failure_display()
        window.archive._publish_archive_game_update_fingerprints()
        publish_consumers = getattr(window.shell, "_publish_archive_catalogue_session_to_consumers", None)
        if callable(publish_consumers) and self._controller.current_session is not None:
            publish_consumers(self._controller.current_session, handle)
        current_session = self._controller.current_session
        if current_session is not None:
            for warning in current_session.discovery_warnings:
                window.shell.append_archive_log(f"Warning: {warning}")
        window.archive.archive_remote_query_pending = False
        window.archive.archive_startup_autoload_defer_preview = False
        window.archive.archive_remote_total_matches = handle.total_matches
        window.archive.archive_filters_dirty = False
        window.archive.archive_result_filter_signature = window.archive._current_archive_filter_signature()
        window.archive.archive_tree.use_remote_model(self._model)
        window.archive.archive_tree.setRootIsDecorated(self._model.view_mode.value != "flat")
        window.archive.archive_tree.setEnabled(True)
        window.archive._schedule_archive_selection_state_update()
        window.shell._schedule_archive_tree_content_autofit()
        window.archive._update_archive_filter_button_state()
        refresh_dmm = getattr(window.archive, "_refresh_archive_dmm_mods_button", None)
        if callable(refresh_dmm):
            refresh_dmm()
        completion = f"Archive catalogue ready. Showing {handle.total_matches:,} entries."
        if current_session is not None:
            cache_detail = (
                "Cache Status: Healthy. The saved archive list was loaded."
                if current_session.cache_hit
                else "Cache Status: Healthy. The archive list was built."
            )
            window.shell._set_archive_cache_health(
                "healthy",
                cache_detail,
                package_root=current_session.package_root,
            )
        window.archive._set_archive_list_status(completion)
        window.archive._set_archive_warmup_overlay(False)
        window.archive._set_archive_load_progress(completion, phase="Ready", percent=100)
        window.shell.set_status_message(completion)
        window.shell.append_archive_log(completion)
        if self._activate_tab_on_publish:
            window.shell._activate_tool_widget(window.shell.archive_browser_tab)
        self._activate_tab_on_publish = False
        self._set_remote_operation_busy(False)
        window.archive._mark_archive_browser_render_ready(reason="catalogue_view")
        if current_session is not None:
            item_finder_warmup = getattr(
                window.archive,
                "archive_item_finder_warmup_controller",
                None,
            )
            start_item_finder_warmup = getattr(item_finder_warmup, "start", None)
            if callable(start_item_finder_warmup):
                start_item_finder_warmup(
                    current_session,
                    ui_generation=self._controller.generation,
                )
            character_finder_warmup = getattr(window.archive, "archive_character_finder_warmup_controller", None)
            if character_finder_warmup is not None:
                character_finder_warmup.start(current_session, ui_generation=self._controller.generation)
        superseded = self._superseded_session_id
        self._superseded_session_id = None
        if (
            superseded
            and self._controller.current_session is not None
            and superseded != self._controller.current_session.session_id
        ):
            try:
                window.archive.archive_catalogue_service.close_archive(
                    superseded,
                    ui_generation=self._controller.generation,
                )
            except (RuntimeError, ValueError):
                window.shell.append_archive_log(
                    "Warning: the superseded archive session will remain until backend shutdown.",
                    verbose=True,
                )
        window.shell._write_heartbeat("running")
        window.shell._release_startup_splash()
        self._structure_requests_enabled = True
        self.request_structure_children("")
        QTimer.singleShot(
            0,
            lambda generation=handle.generation: self._select_item_scope_preview_if_requested(generation),
        )
        try:
            from cdmw.ui.mesh_editor.blender_bridge_flow import refresh_hub_archive_source

            refresh_hub_archive_source(window)
        except Exception:  # noqa: BLE001 - optional hub refresh never affects archive browsing
            pass

    def _handle_facets(self, facets: ArchiveFacetsResult) -> None:
        window = self._window
        window.archive.archive_extension_counts = Counter(
            {facet.key: int(facet.count) for facet in facets.extensions if facet.key}
        )
        window.archive.archive_filtered_dds_count = next(
            (int(facet.count) for facet in facets.extensions if facet.key.casefold() == ".dds"),
            0,
        )
        window.archive._rebuild_archive_extension_filter_choices()
        window.archive._update_archive_filter_button_state()

    def _handle_structure_children(self, parent_path: str, result: ArchiveChildrenResult) -> None:
        parent = normalize_archive_remote_path(parent_path)
        rows = self._structure_rows.setdefault(parent, [])
        if result.offset == 0:
            rows.clear()
        folder_nodes = [child for child in result.children if child.is_folder]
        rows.extend(
            (normalize_archive_remote_path(child.key), int(child.match_count))
            for child in folder_nodes
        )
        if (
            result.next_offset is not None
            and result.children
            and len(folder_nodes) == len(result.children)
        ):
            self._controller.request_structure_children(parent, offset=result.next_offset)
            return
        self._structure_loaded.add(parent)
        self._window.archive_structure_filter_children[parent] = sorted(
            dict(rows).items(),
            key=lambda item: _structure_sort_key(item[0]),
        )
        self._window.archive_structure_filter_state = "ready"
        selected = self._window._current_archive_structure_filter_value()
        self._window._rebuild_archive_structure_filter_controls(
            selected or self._window.archive_structure_filter_pending_value,
            defer_missing_children=True,
        )

    def _restore_selection(self, index: QModelIndex) -> None:
        if not index.isValid():
            return
        selection_model = self._window.archive_tree.selectionModel()
        if selection_model is None:
            return
        self._window.archive_tree.setCurrentIndex(index)
        selection_model.select(index, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        self._window.archive_tree.scrollTo(index)

    def _selection_unavailable(self, _identity: object) -> None:
        return

    def _select_item_scope_preview_if_requested(self, generation: int) -> None:
        pending_generation = self._item_scope_selection_generation
        if pending_generation != generation:
            if pending_generation is not None and pending_generation < generation:
                self._item_scope_selection_generation = None
            return
        self._item_scope_selection_generation = None
        if self.item_set_members:
            # The controller restores the primary's durable identity, even when
            # it is beyond the first page. Do not select an earlier unrelated row.
            return
        if self._window.archive_tree.currentIndex().isValid():
            return

        first_loaded = QModelIndex()
        first_previewable = QModelIndex()
        first_model = QModelIndex()
        row_count = min(self._model.rowCount(), self._model.page_size)
        for row in range(row_count):
            index = self._model.index(row, 0)
            entry = self._model.entry_for_index(index)
            if entry is None:
                continue
            if not first_loaded.isValid():
                first_loaded = index
            if entry.is_previewable and not first_previewable.isValid():
                first_previewable = index
            if entry.extension.casefold() in ARCHIVE_MESH_EXTENSIONS:
                first_model = index
                break

        target = first_model if first_model.isValid() else first_previewable
        if not target.isValid():
            target = first_loaded
        if target.isValid():
            self._restore_selection(target)

    def _handle_failure(self, kind: str, error: object) -> None:
        if not self._active:
            return
        self._failed_operation_kind = kind
        detail = getattr(error, "message", str(error))
        if kind.startswith("structure_"):
            self._window.archive_structure_filter_state = "failed"
            self._window.shell.append_archive_log(
                f"Warning: archive folder filters could not be loaded from the worker: {detail}"
            )
            self._window._rebuild_archive_structure_filter_controls(defer_missing_children=True)
            self.backendFailed.emit(kind, error)
            return
        self._clear_pending_progress()
        self._progress_operation = ""
        window = self._window
        window.archive.archive_remote_query_pending = False
        window.archive._update_archive_filter_button_state()
        window.archive._set_archive_warmup_overlay(False)
        self._set_remote_operation_busy(False)
        message = f"Browse Archives could not finish ({kind}): {detail}"
        if kind in _SESSION_RECOVERY_FAILURES:
            current_session = self.current_session
            if current_session is not None:
                window.shell._set_archive_cache_health(
                    "healthy",
                    "Cache Status: Healthy. The previous archive list is still in use.",
                    package_root=current_session.package_root,
                )
            else:
                window.shell._set_archive_cache_health(
                    "unhealthy",
                    f"Cache Status: Unhealthy. The archive list could not be loaded: {detail}",
                    package_root=self._last_open_root,
                )
        window.shell._write_heartbeat("running")
        window.shell.set_status_message(message)
        window.shell.append_archive_log(message)
        self._record_runtime("archive_backend_v2_failed", operation=kind, error=detail)
        self.backendFailed.emit(kind, error)

    def _handle_actions_safe(self, safe: bool) -> None:
        self._window.archive_remote_actions_safe = bool(safe)
        self._window._schedule_archive_selection_state_update()
        self._record_runtime("archive_backend_actions_safe", safe=bool(safe))


    def _record_runtime(self, event: str, **fields: object) -> None:
        recorder = getattr(self._window, "_record_runtime_event", None)
        if callable(recorder):
            recorder(event, **fields)




__all__ = [
    "ArchiveRemoteExportSelection",
    "ArchiveRemoteWindowBridge",
]
