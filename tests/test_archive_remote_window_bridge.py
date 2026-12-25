from __future__ import annotations

import os
import pytest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QItemSelection, QItemSelectionModel, QModelIndex, QObject, Signal
from PySide6.QtWidgets import QApplication, QLineEdit, QPushButton

from cdmw.domain.archives.catalogue import (
    ArchiveChildNode,
    ArchiveChildrenResult,
    ArchiveDurableIdentity,
    ArchiveEntryDto,
    ArchiveEntryRef,
    ArchiveEntryRole,
    ArchivePage,
    ArchiveQuery,
    ArchiveQueryHandle,
    ArchiveSessionHandle,
    ArchiveViewMode,
)
from cdmw.domain.archives.catalogue_operations import ArchiveExportSelectionKind, PrepareEntriesResult, PrepareEntryResult, ProgressUpdate
from cdmw.models import ArchiveEntry
from cdmw.services.archive_catalogue_service import ArchiveCatalogueService
from cdmw.ui.archive_browser.model import ArchiveBrowserTreeView
from cdmw.ui.archive_browser.remote_model import RemoteArchiveBrowserModel, RemoteChildrenFetch
from cdmw.ui.archive_browser.remote_preview_dependencies import ArchivePreviewDependencySet
from cdmw.ui.archive_browser.remote_window_bridge import ArchiveRemoteWindowBridge
from cdmw.ui.archive_browser.remote_window_identity import normalize_archive_remote_path


_APPLICATION: QApplication | None = None


def _app() -> QApplication:
    global _APPLICATION
    _APPLICATION = QApplication.instance() or QApplication([])
    return _APPLICATION


def _drain_events() -> None:
    app = _app()
    for _ in range(5):
        app.processEvents()


class _ShadowService(QObject):
    result_ready = Signal(str, str, object)
    batch_ready = Signal(str, str, object)
    request_failed = Signal(str, object)
    request_cancelled = Signal(str)
    progress = Signal(str, object)

    compatibility_entry = staticmethod(ArchiveCatalogueService.compatibility_entry)


class _ShadowWindow(QObject):
    def __init__(self) -> None:
        super().__init__()
        self.shell = self
        self.archive = self
        self.textures = self
        self.archive_catalogue_service = _ShadowService(self)
        self._clear_archive_failure_display = lambda: None
        self._publish_archive_game_update_fingerprints = lambda: None
        self.archive_package_root_edit = QLineEdit("C:/Game", parent=None)
        self.archive_entries = [_legacy(0)]
        self.archive_filtered_entries = list(self.archive_entries)
        self.archive_remote_actions_safe = True
        self.archive_filters_dirty = False
        self.archive_extension_picker_dialog = None
        self.archive_scan_finalize_pending = False
        self.archive_startup_saved_filter_apply_pending = False
        self.worker_thread = None
        self._shutting_down = False
        self.logs: list[str] = []
        self.cache_health: list[tuple[str, str, str]] = []

    def _schedule_archive_selection_state_update(self):
        pass

    def append_archive_log(self, message: str, **_kwargs: object) -> None:
        self.logs.append(message)

    def _set_archive_cache_health(self, state: str, reason: str, *, package_root: str = "") -> None:
        self.cache_health.append((state, reason, package_root))


class _RemoteExportWindow(_ShadowWindow):
    def __init__(self) -> None:
        super().__init__()
        self.shell = self
        self.archive = self
        self.textures = self
        self.archive_tree = ArchiveBrowserTreeView()


def _legacy(entry_id: int, path: str | None = None) -> ArchiveEntry:
    return ArchiveEntry(
        path=path or f"character/file_{entry_id}.pac",
        pamt_path=Path("C:/Game/0009/0.pamt"),
        paz_file=Path("C:/Game/0009/0.paz"),
        offset=entry_id * 10,
        comp_size=10,
        orig_size=20,
        flags=0,
        paz_index=0,
    )


def _remote(entry_id: int, path: str | None = None, *, extension: str = ".pac") -> ArchiveEntryDto:
    resolved = path or f"character/file_{entry_id}.pac"
    return ArchiveEntryDto(
        "session-a",
        entry_id,
        ArchiveDurableIdentity(resolved.upper(), "c:\\game\\0009\\0.pamt", 0, entry_id * 10),
        resolved,
        "C:/Game/0009/0.pamt",
        "C:/Game/0009/0.paz",
        0,
        entry_id * 10,
        10,
        20,
        0,
        extension,
        "0009/0.pamt",
        ArchiveEntryRole.MODEL,
        "model_mesh_physics",
        True,
    )


def test_catalogue_status_reaches_shell_from_the_real_archive_workspace() -> None:
    from cdmw.ui.archive_browser.workspace import ArchiveBrowserWorkspace
    from cdmw.ui.shell.workbench import WorkbenchWindow

    _app()
    shell = WorkbenchWindow()
    workspace = ArchiveBrowserWorkspace(shell)
    shell.archive = workspace
    workspace.archive_catalogue_service = _ShadowService(workspace)
    workspace.archive_tree = ArchiveBrowserTreeView(workspace)
    messages: list[str] = []
    shell.set_status_message = messages.append
    try:
        bridge = ArchiveRemoteWindowBridge(workspace)
        bridge.controller.statusChanged.emit("Loading archive catalogue...")
        assert messages == ["Loading archive catalogue..."]
    finally:
        shell.deleteLater()
        _drain_events()


def test_folder_filters_that_cannot_load_are_logged_in_the_real_workspace() -> None:
    from cdmw.ui.archive_browser.workspace import ArchiveBrowserWorkspace
    from cdmw.ui.shell.workbench import WorkbenchWindow

    _app()
    shell = WorkbenchWindow()
    workspace = ArchiveBrowserWorkspace(shell)
    shell.archive = workspace
    workspace.archive_catalogue_service = _ShadowService(workspace)
    workspace.archive_tree = ArchiveBrowserTreeView(workspace)
    workspace._rebuild_archive_structure_filter_controls = lambda *_args, **_kwargs: None
    logged: list[str] = []
    shell.append_archive_log = logged.append
    try:
        bridge = ArchiveRemoteWindowBridge(workspace)
        bridge._active = True
        bridge._handle_failure("structure_children", RuntimeError("the reader stopped"))
        assert workspace.archive_structure_filter_state == "failed"
        assert len(logged) == 1 and "the reader stopped" in logged[0]
    finally:
        shell.deleteLater()
        _drain_events()


def test_v2_bridge_only_offers_session_recovery_for_catalogue_failures() -> None:
    _app()
    window = _RemoteExportWindow()
    window.archive_remote_query_pending = True
    window._update_archive_filter_button_state = lambda: None
    window._set_archive_warmup_overlay = lambda _visible: None
    window.set_busy = lambda _busy, **_kwargs: None
    window.set_status_message = lambda _message: None
    window._record_runtime_event = lambda _event, **_fields: None
    heartbeats: list[str] = []
    window._write_heartbeat = heartbeats.append
    bridge = ArchiveRemoteWindowBridge(window)
    failures: list[tuple[str, str]] = []
    bridge.backendFailed.connect(lambda kind, detail: failures.append((kind, detail)))

    bridge._handle_failure("selection_lookup", RuntimeError("selection lookup failed"))
    bridge._handle_failure("open", RuntimeError("worker unavailable"))

    assert [kind for kind, error in failures] == ["selection_lookup", "open"]
    assert str(failures[-1][1]) == "worker unavailable"
    assert len(window.cache_health) == 1
    assert window.cache_health[0][0] == "unhealthy"
    # The start no longer waits for the archives, so a later crash is not blamed on them.
    assert heartbeats[-1] == "running"


def test_v2_bridge_maps_real_progress_contract_fields() -> None:
    _app()
    window = _RemoteExportWindow()
    updates: list[tuple[int, int, str]] = []
    window._handle_archive_scan_progress = lambda current, total, detail: updates.append((current, total, detail))
    bridge = ArchiveRemoteWindowBridge(window)

    bridge._handle_progress(
        "open",
        ProgressUpdate(completed=17, total=40, phase="fingerprint_scan", current_item="0009/0.pamt"),
    )

    assert updates == [(17, 40, "Fingerprint scan: 0009/0.pamt")]


def test_structure_paths_share_normalization_across_requests_and_paged_results() -> None:
    _app()
    window = _RemoteExportWindow()
    window.archive_structure_filter_state = "warming"
    window.archive_structure_filter_children = {}
    window.archive_structure_filter_pending_value = ""
    window._current_archive_structure_filter_value = lambda: ""
    rebuilds: list[tuple[str, bool]] = []
    window._rebuild_archive_structure_filter_controls = (
        lambda selected="", *, defer_missing_children=False: rebuilds.append(
            (selected, defer_missing_children)
        )
    )
    bridge = ArchiveRemoteWindowBridge(window)
    bridge._controller._current_session = ArchiveSessionHandle(
        "session-a",
        "C:/Game",
        "fingerprint",
        4,
        2,
        True,
    )
    bridge._structure_requests_enabled = True
    requests: list[tuple[str, int]] = []
    bridge._controller.request_structure_children = (
        lambda parent="", *, offset=0: requests.append((parent, offset))
    )

    assert normalize_archive_remote_path("\\ROOT\\Characters/") == "root/characters"
    assert normalize_archive_remote_path("///") == ""
    bridge.request_structure_children("\\")
    bridge.request_structure_children("\\ROOT\\Characters/")

    bridge._handle_structure_children(
        "ROOT\\Characters/",
        ArchiveChildrenResult(
            "session-a",
            "",
            (
                ArchiveChildNode("Root\\Characters\\Heads/", "Heads", True, 3),
                ArchiveChildNode("ROOT/CHARACTERS/01", "01", True, 2),
            ),
            False,
            offset=0,
            total_children=3,
            next_offset=2,
        ),
    )
    bridge._handle_structure_children(
        "root/characters",
        ArchiveChildrenResult(
            "session-a",
            "",
            (
                ArchiveChildNode("/root/characters/HEADS", "HEADS", True, 4),
                ArchiveChildNode("root/characters/readme.txt", "readme.txt", False, 1),
            ),
            False,
            offset=2,
            total_children=3,
            next_offset=None,
        ),
    )
    bridge.request_structure_children("/ROOT/CHARACTERS/")

    assert requests == [("", 0), ("root/characters", 0), ("root/characters", 2)]
    assert window.archive_structure_filter_children["root/characters"] == [
        ("root/characters/01", 2),
        ("root/characters/heads", 4),
    ]
    assert window.archive_structure_filter_state == "ready"
    assert rebuilds == [("", True)]


def test_v2_bridge_resets_each_operation_and_scales_query_progress_separately() -> None:
    _app()
    window = _RemoteExportWindow()
    resets: list[bool] = []
    displayed: list[tuple[str, dict[str, object]]] = []
    updates: list[tuple[int, int, str]] = []
    window._reset_archive_load_progress = lambda: resets.append(True)
    window._update_archive_filter_button_state = lambda: None
    window._set_archive_load_progress = lambda text, **kwargs: displayed.append((text, kwargs))
    window._set_archive_warmup_overlay = lambda *_args, **_kwargs: None
    window.set_status_message = lambda _message: None
    window._handle_archive_scan_progress = lambda current, total, detail: updates.append((current, total, detail))
    bridge = ArchiveRemoteWindowBridge(window)

    bridge._begin_pending("Applying archive filters...", operation="query")
    bridge._handle_progress("query", ProgressUpdate(25, 100, "query_scan"))

    assert resets == [True]
    assert displayed == [
        (
            "Applying archive filters...",
            {"phase": "Filtering", "percent": 1, "allow_decrease": True},
        )
    ]
    assert updates == [(25, 100, "Filter query scan")]


def test_targeted_page_or_folder_retry_does_not_leave_the_browser_in_publication_mode() -> None:
    _app()
    window = _RemoteExportWindow()
    window.archive_remote_query_pending = False
    messages = []
    window.set_status_message = messages.append
    bridge = ArchiveRemoteWindowBridge(window)
    publications = []
    bridge._begin_pending = lambda *args, **kwargs: publications.append(args)
    bridge.controller.retry_failed_operation = lambda: True
    for kind in ("page", "children", "structure_children", "selection"):
        bridge._failed_operation_kind = kind
        assert bridge.retry_failed_operation()
        assert not window.archive_remote_query_pending and not publications
    assert messages == ["Retrying archive operation..."] * 4
    bridge._failed_operation_kind = "stage_page"
    assert bridge.retry_failed_operation()
    assert len(publications) == 1


def test_v2_bridge_scopes_busy_state_and_cancel_keeps_existing_view() -> None:
    _app()
    window = _RemoteExportWindow()
    window.archive_scan_button = QPushButton("Scan")
    window.archive_refresh_scan_button = QPushButton("Refresh")
    window._update_archive_filter_button_state = lambda: None
    window._set_archive_warmup_overlay = lambda *_args, **_kwargs: None
    progress: list[tuple[str, str, int]] = []
    window._set_archive_load_progress = lambda text, **kwargs: progress.append(
        (text, str(kwargs.get("phase", "")), int(kwargs.get("percent", 0)))
    )
    window.set_status_message = lambda _message: None
    bridge = ArchiveRemoteWindowBridge(window)
    window.archive_remote_query_pending = True

    bridge._set_remote_operation_busy(True)

    assert window.archive_tree.isEnabled()
    assert not window.archive_scan_button.isEnabled()
    assert window.archive_refresh_scan_button.text() == "Cancel"
    assert bridge.cancel_pending_update()
    assert window.archive_refresh_scan_button.text() == "Refresh"
    assert progress[-1] == ("Archive catalogue loading cancelled.", "Ready", 100)
    assert window.cache_health[-1][0] == "unknown"


def test_remote_export_selection_uses_session_ids_without_materializing_global_entries() -> None:
    _app()
    window = _RemoteExportWindow()
    bridge = ArchiveRemoteWindowBridge(window)
    handle = ArchiveQueryHandle("session-a", "query-a", 5, 2)
    bridge.model.publish_query(handle, view_mode=ArchiveViewMode.FLAT, prime=False)
    rows = (
        _remote(7, "texture/albedo.dds", extension=".dds"),
        _remote(8, "texture/normal.dds", extension=".dds"),
    )
    assert bridge.model.accept_page(ArchivePage("session-a", "query-a", 5, 2, 0, rows))
    selection_model = window.archive_tree.selectionModel()
    assert selection_model is not None
    selection_model.select(
        bridge.model.index(0, 0),
        QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
    )
    selection_model.select(
        bridge.model.index(1, 0),
        QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
    )

    selection = bridge.selected_export_selection()

    assert selection is not None
    assert selection.selection_kind is ArchiveExportSelectionKind.ENTRY_IDS
    assert selection.entry_ids == (7, 8)
    assert selection.requested_count == 2
    assert selection.all_dds
    assert selection.dds_count == 2
    assert selection.workflow_paths == ("0009/texture/albedo.dds", "0009/texture/normal.dds")
    assert not hasattr(window, "archive_entries_by_path")

    window.archive_tree.setCurrentIndex(bridge.model.index(0, 0))
    family_selection = bridge.current_family_export_selection()
    assert family_selection is not None
    assert family_selection.selection_kind is ArchiveExportSelectionKind.FAMILY
    assert family_selection.family_entry_id == 7
    assert not family_selection.include_package_root


def test_remote_current_entry_reuses_worker_prepared_dependency_snapshot() -> None:
    _app()
    window = _RemoteExportWindow()
    bridge = ArchiveRemoteWindowBridge(window)
    row = _remote(7, "character/model/hero.pac")
    bridge.model.publish_query(
        ArchiveQueryHandle("session-a", "query-a", 1, 1),
        view_mode=ArchiveViewMode.FLAT,
        prime=False,
    )
    assert bridge.model.accept_page(ArchivePage("session-a", "query-a", 1, 1, 0, (row,)))
    window.archive_tree.setCurrentIndex(bridge.model.index(0, 0))
    prepared = PrepareEntryResult(
        ArchiveEntryRef(row.session_id, row.entry_id, row.identity, row.path),
        "C:/cache/hero.pac",
        row.original_size,
        "sha-hero",
        "prepared test source",
    )
    snapshot = ArchivePreviewDependencySet.from_dtos(
        row,
        (),
        total_candidates=0,
        truncated=False,
        prepared={row.entry_id: prepared},
    )
    assert bridge._preview_dependencies is not None
    bridge._preview_dependencies._remember_snapshot(snapshot)

    current = bridge.current_compatibility_entry()

    assert current is snapshot.selected_entry
    assert current.prepared_path == Path("C:/cache/hero.pac")


def test_stale_preview_dependency_request_does_not_publish_a_terminal_failure() -> None:
    _app()
    window = _RemoteExportWindow()
    bridge = ArchiveRemoteWindowBridge(window)
    first = _remote(7, "character/model/first.pac")
    current = _remote(8, "character/model/current.pac")
    bridge.model.publish_query(
        ArchiveQueryHandle("session-a", "query-a", 1, 2),
        view_mode=ArchiveViewMode.FLAT,
        prime=False,
    )
    assert bridge.model.accept_page(
        ArchivePage("session-a", "query-a", 1, 2, 0, (first, current))
    )
    window.archive_tree.setCurrentIndex(bridge.model.index(1, 0))
    stale_entry = ArchiveCatalogueService.compatibility_entry(first)
    failures: list[tuple[int, str]] = []
    bridge.previewDependenciesFailed.connect(
        lambda request_id, message: failures.append((request_id, message))
    )

    assert not bridge.request_preview_dependencies(41, stale_entry)
    assert failures == []


def test_texture_request_reuses_dependencies_only_for_its_current_generation() -> None:
    _app()
    window = _RemoteExportWindow()
    bridge = ArchiveRemoteWindowBridge(window)
    row = _remote(7, "character/model/hero.pac")
    bridge.model.publish_query(
        ArchiveQueryHandle("session-a", "query-a", 1, 1),
        view_mode=ArchiveViewMode.FLAT, prime=False,
    )
    assert bridge.model.accept_page(ArchivePage("session-a", "query-a", 1, 1, 0, (row,)))
    window.archive_tree.setCurrentIndex(bridge.model.index(0, 0))
    requested = []
    bridge._preview_dependencies.request = lambda _row, **kwargs: requested.append(kwargs) or True
    window.archive._archive_texture_request_loading = True
    window.archive._archive_texture_request_id = 42
    entry = bridge.current_compatibility_entry()
    assert bridge.request_preview_dependencies(41, entry)
    assert bridge.request_preview_dependencies(42, entry)
    window.archive._archive_texture_request_loading = False
    assert bridge.request_preview_dependencies(43, entry)
    assert [request["reuse_prepared"] for request in requested] == [False, True, False]


def test_catalogue_publication_does_not_select_or_preview_the_first_row() -> None:
    _app()
    window = _RemoteExportWindow()
    bridge = ArchiveRemoteWindowBridge(window)
    handle = ArchiveQueryHandle("session-a", "query-startup", 9, 2)
    bridge.model.publish_query(handle, view_mode=ArchiveViewMode.FLAT, prime=False)
    rows = (
        _remote(7, "actionchart/common.paac", extension=".paac"),
        _remote(8, "equipment/item.pac", extension=".pac"),
    )
    assert bridge.model.accept_page(ArchivePage("session-a", "query-startup", 9, 2, 0, rows))
    current_changes: list[tuple[object, object]] = []
    window.archive_tree.currentItemChanged.connect(
        lambda current, previous: current_changes.append((current, previous))
    )

    bridge._select_item_scope_preview_if_requested(9)
    bridge._selection_unavailable(None)
    _drain_events()

    assert not window.archive_tree.currentIndex().isValid()
    assert window.archive_tree.selectedItems() == []
    assert current_changes == []


def test_item_scope_selection_prefers_a_model_for_preview() -> None:
    _app()
    window = _RemoteExportWindow()
    bridge = ArchiveRemoteWindowBridge(window)
    handle = ArchiveQueryHandle("session-a", "query-item", 9, 3)
    bridge.model.publish_query(handle, view_mode=ArchiveViewMode.FLAT, prime=False)
    rows = (
        _remote(7, "ui/icon/item.dds", extension=".dds"),
        _remote(8, "equipment/item.pac", extension=".pac"),
        _remote(9, "equipment/item.xml", extension=".xml"),
    )
    assert bridge.model.accept_page(ArchivePage("session-a", "query-item", 9, 3, 0, rows))
    bridge._item_scope_selection_generation = 9

    bridge._select_item_scope_preview_if_requested(9)

    selected = bridge.model.entry_for_index(window.archive_tree.currentIndex())
    assert selected is not None
    assert selected.entry_id == 8


def test_worn_set_scope_seeds_primary_beyond_first_page_and_preserves_file_selection(monkeypatch) -> None:
    from cdmw.domain.archives.catalogue import ArchiveLookupResult
    from cdmw.ui.archive_browser.preview_d3d11_parts import ArchivePreviewD3D11PartsMixin
    _app()
    window = _RemoteExportWindow()
    window.archive_clear_asset_scope_button = QPushButton()
    bridge = ArchiveRemoteWindowBridge(window)
    bridge.controller._current_session = ArchiveSessionHandle("session-a", "C:/Game", "fp", 900, 1, True)
    requests, queries, renders = [], [], []
    monkeypatch.setattr(bridge, "_begin_pending", lambda *args, **kwargs: None)
    monkeypatch.setattr(window.archive_catalogue_service, "resolve_entries", lambda request, **_: requests.append(request) or "resolve-set", raising=False)
    monkeypatch.setattr(bridge.controller, "apply_query", lambda query, **kwargs: queries.append((query, kwargs)) or 12)
    lower, upper, dropped = _remote(1, "a_lb_01.pac"), _remote(800, "a_ub_01.pac"), _remote(3, "dropitem/a.pac")
    assert bridge.apply_entry_id_scope((1, 800, 3), label="Armor", worn_set=True)
    assert requests[0].entry_ids == (1, 800, 3)
    window.archive_catalogue_service.result_ready.emit("resolve-set", "resolve_entries",
        ArchiveLookupResult("session-a", (lower, dropped, upper), 3, False))
    assert bridge.item_set_members == (upper, lower)
    assert queries[0][1]["selection_identity"] == upper.identity
    primary = ArchiveCatalogueService.compatibility_entry(upper)
    key = ArchivePreviewD3D11PartsMixin._archive_d3d11_prefab_entry_key(primary)
    assert window.archive_d3d11_prefab_component_selections[key] == {lower.path}
    handle = ArchiveQueryHandle("session-a", "set", 12, 2)
    bridge.model.publish_query(handle, view_mode=ArchiveViewMode.FLAT, prime=False)
    assert bridge.model.accept_page(ArchivePage("session-a", "set", 12, 2, 0, (lower, upper)))
    window.archive_tree.setCurrentIndex(bridge.model.index(0, 0))
    # A shared prepared snapshot must never replace the selected row's output authority.
    prepared = {dto.entry_id: PrepareEntryResult(ArchiveEntryRef(dto.session_id, dto.entry_id, dto.identity, dto.path),
                                                f"C:/Cache/{dto.entry_id}.bin", dto.original_size, "sha256")
                for dto in (upper, lower)}
    snapshot = ArchivePreviewDependencySet.from_dtos(upper, (lower,), total_candidates=1, truncated=False, prepared=prepared)
    monkeypatch.setattr(bridge, "prepared_dependencies_for", lambda _: snapshot)
    assert bridge.current_compatibility_entry().path == lower.path
    assert bridge.current_preview_entry().path == upper.path
    snapshot = ArchivePreviewDependencySet.from_dtos(lower, (upper,), total_candidates=1, truncated=False, prepared=prepared)
    assert bridge.current_preview_entry().path == upper.path
    bridge.item_set_preview_requested = True
    window.archive_preview_request_entry = primary
    assert bridge.keep_item_set_preview(ArchiveCatalogueService.compatibility_entry(lower))
    window._render_archive_preview = lambda entry, **kwargs: renders.append((entry, kwargs))
    window.archive_remote_bridge = bridge
    window._current_archive_entry = bridge.current_compatibility_entry
    window._startup_benchmark_enabled = lambda: False
    window._archive_tree_item_kind = lambda _: "file"
    from cdmw.ui.archive_browser.preview_result import ArchivePreviewResultMixin
    ArchivePreviewResultMixin._handle_archive_current_item_change(window, object(), None)
    assert not renders
    bridge.preview_only_current_file()
    assert not bridge.item_set_active and renders[-1][0].path == lower.path
    assert renders[-1][1] == {"force": True}
    assert key not in window.archive_d3d11_prefab_component_selections
    window.archive_d3d11_prefab_component_selections[key] = {"previous-manual.pac"}
    assert bridge.apply_entry_id_scope((1, 800), label="Armor", worn_set=True)
    window.archive_catalogue_service.result_ready.emit("resolve-set", "resolve_entries",
        ArchiveLookupResult("session-a", (lower, upper), 2, False))
    bridge._clear_item_set_scope()
    assert window.archive_d3d11_prefab_component_selections[key] == {"previous-manual.pac"}


def test_item_finder_open_of_a_helm_with_a_female_copy_previews_one_helm(monkeypatch) -> None:
    """Kuku Marni Laser Helm, as Show Exact Links and double-click scope it (Fredric,
    2026-11-17: "it opened it twice"). The female helm stays in the file list but is not
    added to the male helm's preview as a second part."""
    from dataclasses import replace
    from cdmw.domain.archives.catalogue import ArchiveLookupResult
    from cdmw.ui.archive_browser.preview_d3d11_parts import ArchivePreviewD3D11PartsMixin
    _app()
    window = _RemoteExportWindow()
    window.archive_clear_asset_scope_button = QPushButton()
    bridge = ArchiveRemoteWindowBridge(window)
    bridge.controller._current_session = ArchiveSessionHandle("session-a", "C:/Game", "fp", 900, 1, True)
    requests, queries = [], []
    monkeypatch.setattr(bridge, "_begin_pending", lambda *args, **kwargs: None)
    monkeypatch.setattr(window.archive_catalogue_service, "resolve_entries", lambda request, **_: requests.append(request) or "resolve-set", raising=False)
    monkeypatch.setattr(bridge.controller, "apply_query", lambda query, **kwargs: queries.append((query, kwargs)) or 12)
    scope = (
        _remote(219249, "character/bin__/prefab/1_pc/01_phm/armor/13_hel/cd_phm_00_hel_00_0363_index01_c.prefab", extension=".prefab"),
        _remote(223625, "character/bin__/prefab/1_pc/02_phw/armor/13_hel/cd_phw_01_hel_00_0363_index01_c.prefab", extension=".prefab"),
        replace(_remote(241806, "character/model/1_pc/1_phm/armor/13_hel/cd_phm_00_hel_00_0363.pac"), original_size=358376),
        replace(_remote(245521, "character/model/1_pc/2_phw/armor/13_hel/cd_phw_01_hel_00_0363.pac"), original_size=351507),
        _remote(2084028, "ui/texture/icon/itemicon_prefab_cd_phm_00_hel_00_0363_c.dds", extension=".dds"),
        _remote(2084029, "ui/texture/icon/itemicon_prefab_cd_phm_00_hel_00_0363_index01_c.dds", extension=".dds"),
    )
    male, female = scope[2], scope[3]
    # Each helm prefab lists its own wearer's helm (the installed game, 2026-11-17).
    lists = {f"C:/Cache/{scope[0].entry_id}.bin": (male.path,), f"C:/Cache/{scope[1].entry_id}.bin": (female.path,)}
    prepares = []
    monkeypatch.setattr(window.archive_catalogue_service, "prepare_entries", lambda request, **_: prepares.append(request) or "prepare-set", raising=False)
    monkeypatch.setattr(bridge._item_set_scope, "_prefab_reader", lambda path: lists[path], raising=False)
    assert bridge.apply_entry_id_scope(tuple(row.entry_id for row in scope), label="Item Finder: Kuku Marni Laser Helm",
                                       preferred_prefab_stems=("cd_phm_00_hel_00_0363_index01_c", "cd_phw_01_hel_00_0363_index01_c",
                                                               "cd_phm_00_hel_00_0363", "cd_phw_01_hel_00_0363"),
                                       worn_set=True)
    window.archive_catalogue_service.result_ready.emit("resolve-set", "resolve_entries",
        ArchiveLookupResult("session-a", scope, len(scope), False))
    prepared = tuple(PrepareEntryResult(ArchiveEntryRef(dto.session_id, dto.entry_id, dto.identity, dto.path),
                                        f"C:/Cache/{dto.entry_id}.bin", 1998, "sha256") for dto in scope[:2])
    window.archive_catalogue_service.result_ready.emit("prepare-set", "prepare_entry",
        PrepareEntriesResult("session-a", prepared, 2, 2, 3996))
    assert bridge.item_set_members == (male,)
    assert [request.entry_ids for request in prepares] == [(219249, 223625)]
    assert not bridge.item_set_active
    assert queries[0][0].entry_ids == tuple(row.entry_id for row in scope)  # Browse still lists every file.
    assert queries[0][1]["selection_identity"] == male.identity
    key = ArchivePreviewD3D11PartsMixin._archive_d3d11_prefab_entry_key(ArchiveCatalogueService.compatibility_entry(male))
    assert female.path.casefold() not in window.archive_d3d11_prefab_component_selections.get(key, set())


@pytest.mark.parametrize("lifecycle", ("shutdown", "destroy"))
def test_item_set_discovery_cancels_on_shutdown_or_workspace_destruction(monkeypatch, lifecycle) -> None:
    from PySide6.QtCore import QCoreApplication, QEvent
    from cdmw.domain.archives.catalogue import ArchiveLookupResult
    _app()
    window = _RemoteExportWindow()
    service = _ShadowService()  # Outlives the workspace, like an in-flight worker reply.
    window.archive_catalogue_service = service
    window.archive_clear_asset_scope_button = QPushButton()
    cancelled, queries = [], []
    service.resolve_entries = lambda *args, **kwargs: "pending-set"
    service.cancel = lambda request: cancelled.append(request)
    bridge = ArchiveRemoteWindowBridge(window)
    bridge.controller._current_session = ArchiveSessionHandle("session-a", "C:/Game", "fp", 900, 1, True)
    monkeypatch.setattr(bridge, "_begin_pending", lambda *args, **kwargs: None)
    monkeypatch.setattr(bridge.controller, "apply_query", lambda *args, **kwargs: queries.append(args))
    assert bridge.apply_entry_id_scope((1, 2), label="Armor", worn_set=True)
    if lifecycle == "shutdown":
        window._shutting_down = True
        bridge.cancel_preview_dependencies(clear_snapshot=True)
        assert not bridge.item_set_members
    else:
        window.deleteLater()
        QCoreApplication.sendPostedEvents(window, QEvent.DeferredDelete)
    service.result_ready.emit("pending-set", "resolve_entries", ArchiveLookupResult(
        "session-a", (_remote(1), _remote(2)), 2, False))
    assert cancelled == ["pending-set"] and not queries


def test_remote_export_selection_represents_folder_and_filtered_query_server_side() -> None:
    _app()
    window = _RemoteExportWindow()
    bridge = ArchiveRemoteWindowBridge(window)
    handle = ArchiveQueryHandle("session-a", "query-folder", 6, 43)
    bridge.model.publish_query(handle, view_mode=ArchiveViewMode.FOLDERS, prime=False)
    fetch = RemoteChildrenFetch("session-a", "query-folder", 6, "root", None, None, 0, 512)
    assert bridge.model.accept_children(
        fetch,
        ArchiveChildrenResult(
            "session-a",
            "query-folder",
            (ArchiveChildNode("0009/texture", "texture", True, 43),),
            False,
            offset=0,
            total_children=1,
            next_offset=None,
        ),
    )
    folder_index = bridge.model.index(0, 0, QModelIndex())
    selection_model = window.archive_tree.selectionModel()
    assert selection_model is not None
    selection_model.select(
        folder_index,
        QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows,
    )

    folder_selection = bridge.selected_export_selection()

    assert folder_selection is not None
    assert folder_selection.selection_kind is ArchiveExportSelectionKind.FOLDER
    assert folder_selection.query_id == "query-folder"
    assert folder_selection.folder_path == "0009/texture"
    assert folder_selection.requested_count == 43
    # Folder nodes carry entry paths, so the export must match and lay out in that
    # namespace; matching package-root paths resolved nothing for any tree folder.
    assert folder_selection.include_package_root is False

    bridge.controller._current_query = ArchiveQuery("session-a", extensions=(".dds",))
    filtered_selection = bridge.filtered_export_selection()
    assert filtered_selection is not None
    assert filtered_selection.selection_kind is ArchiveExportSelectionKind.QUERY
    assert filtered_selection.query_id == "query-folder"
    assert filtered_selection.requested_count == 43
    assert filtered_selection.all_dds
    assert filtered_selection.dds_count == 43


def test_remote_export_rejects_an_explicit_selection_larger_than_the_protocol_bound() -> None:
    _app()
    window = _RemoteExportWindow()
    bridge = ArchiveRemoteWindowBridge(window)
    bridge.model.publish_query(
        ArchiveQueryHandle("session-a", "query-large", 7, 5_000),
        view_mode=ArchiveViewMode.FLAT,
        prime=False,
    )
    selection_model = window.archive_tree.selectionModel()
    assert selection_model is not None
    selection_model.select(
        QItemSelection(bridge.model.index(0, 0), bridge.model.index(4_096, 0)),
        QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows,
    )

    assert bridge.selected_export_selection() is None
    assert bridge.export_selection_error == (
        "Select at most 4,096 individual files, or use Extract Filtered for a larger set."
    )


def test_a_plain_rescan_records_the_previous_session_for_closure() -> None:
    """Only a forced Refresh used to record it, so ordinary Scans leaked sessions.

    Every open creates a fresh backend session regardless of `force_refresh`, and the
    old one holds a generation lease, mapped package files and a compiled-query cache
    until it is closed. Changing roots and rescanning accumulated all of it.
    """

    _app()
    window = _RemoteExportWindow()
    window.archive_remote_query_pending = False
    window._update_archive_filter_button_state = lambda: None
    window._set_archive_warmup_overlay = lambda *_args, **_kwargs: None
    window.set_busy = lambda *_args, **_kwargs: None
    window.set_status_message = lambda *_args, **_kwargs: None
    window._record_runtime_event = lambda *_args, **_kwargs: None
    window._rebuild_archive_structure_filter_controls = lambda **_kwargs: None
    window._capture_archive_filter_state = lambda: {}
    window._set_archive_load_progress = lambda *_args, **_kwargs: None
    bridge = ArchiveRemoteWindowBridge(window)
    from types import SimpleNamespace
    configured_folders = ["Extras/Old", "My backups"]
    window.settings = SimpleNamespace(value=lambda key, default: configured_folders if key == "archive/ignored_folders_override" else default)
    open_calls = []
    bridge._controller.open_archive = lambda *args, **kwargs: open_calls.append((args, kwargs))

    handle = ArchiveSessionHandle("session-old", "C:/Game", "fingerprint", 3, 2, True)
    bridge._controller._current_session = handle
    assert bridge.current_session is handle

    bridge.open_archive(Path("C:/games/Crimson Desert"), force_refresh=False, activate_tab=False)

    assert bridge._superseded_session_id == "session-old"
    assert open_calls[-1][1]["ignored_folders"] == ("Extras/Old", "My backups")
    assert open_calls[-1][1]["use_default_ignored_folders"] is False
    configured_folders.append("Added later")
    assert open_calls[-1][1]["ignored_folders"] == ("Extras/Old", "My backups")


def test_item_names_only_rerun_the_query_when_that_cannot_disturb_the_user() -> None:
    _app()
    window = _RemoteExportWindow()
    bridge = ArchiveRemoteWindowBridge(window)
    calls: list[tuple[str, bool]] = []
    bridge._controller.refresh_item_names = (  # type: ignore[method-assign]
        lambda session_id, *, allow_requery: calls.append((session_id, allow_requery)) or "pages"
    )

    assert bridge.refresh_item_names("session-a") == "pages"
    # Unapplied filter edits would be stamped as applied by a requery.
    window.archive_filters_dirty = True
    bridge.refresh_item_names("session-a")
    window.archive_filters_dirty = False
    # A query the user is waiting for, or an Item Finder scope, is left alone too.
    window.archive_remote_query_pending = True
    bridge.refresh_item_names("session-a")
    window.archive_remote_query_pending = False
    bridge.item_set_active = True
    bridge.refresh_item_names("session-a")
    bridge.item_set_active = False
    bridge._item_scope_selection_generation = 4
    bridge.refresh_item_names("session-a")

    assert calls == [
        ("session-a", True),
        ("session-a", False),
        ("session-a", False),
        ("session-a", False),
        ("session-a", False),
    ]
