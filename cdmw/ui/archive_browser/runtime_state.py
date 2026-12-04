"""Archive worker references and timers owned by the archive workspace."""

from __future__ import annotations

from collections import Counter, OrderedDict, deque
import os
import threading

from PySide6.QtCore import QEvent, QObject, QProcess, Qt, QTimer
from PySide6.QtWidgets import QApplication

from cdmw.services.archive_catalogue_service import ArchiveCatalogueService
from cdmw.ui.shell.archive_backend_client import ArchiveBackendClient
from cdmw.ui.app_event_hub import install_app_event_filter


_user32 = None


def _native_input_user32():
    """A private user32 loader, typed once.

    Setting `restype` on `ctypes.windll.user32` changes the function for every
    module in the process: `GetForegroundWindow` then returned None instead of 0
    without a foreground window, and `int()` of it raised elsewhere.
    """

    global _user32
    if _user32 is None:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32")
        user32.GetLastInputInfo.restype = wintypes.BOOL
        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        user32.GetAsyncKeyState.restype = ctypes.c_short
        _user32 = user32
    return _user32


def _native_input_state() -> tuple[int, bool, bool] | None:
    """Include input consumed by embedded native renderers, outside Qt's filter."""
    import ctypes
    from ctypes import wintypes

    class LastInputInfo(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

    user32 = _native_input_user32()
    info = LastInputInfo()
    info.cbSize = ctypes.sizeof(info)
    if not user32.GetLastInputInfo(ctypes.byref(info)):
        return None
    foreground = user32.GetForegroundWindow()
    process_id = wintypes.DWORD()
    user32.GetWindowThreadProcessId(foreground, ctypes.byref(process_id))
    mouse_held = any(user32.GetAsyncKeyState(button) & 0x8000 for button in (1, 2, 4, 5, 6))
    return info.dwTime, process_id.value == os.getpid(), mouse_held


#: The input events that count as the user working in the window.
ARCHIVE_UI_ACTIVITY_EVENT_TYPES = (
    QEvent.Type.KeyPress, QEvent.Type.KeyRelease, QEvent.Type.MouseButtonPress,
    QEvent.Type.MouseButtonRelease, QEvent.Type.MouseButtonDblClick,
    QEvent.Type.MouseMove, QEvent.Type.Wheel, QEvent.Type.FocusIn,
    QEvent.Type.TabletMove, QEvent.Type.TouchUpdate,
)


class _ArchiveUiActivityFilter(QObject):
    """Let archive warmups yield to input anywhere in the application."""

    def __init__(self, archive):
        super().__init__(archive)
        self._last_native_input = None
        self._native_input_timer = QTimer(self)
        self._native_input_timer.setInterval(200)
        self._native_input_timer.timeout.connect(self._poll_native_input)
        if os.name == "nt":
            self._poll_native_input()
            self._native_input_timer.start()

    def _poll_native_input(self):
        archive = self.parent()
        if archive.shell._shutting_down:
            self._native_input_timer.stop()
            return
        state = _native_input_state()
        if state is None:
            return
        timestamp, in_app, mouse_held = state
        previous, self._last_native_input = self._last_native_input, timestamp
        if in_app and (mouse_held or (previous is not None and timestamp != previous)):
            archive._note_archive_ui_activity()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() in ARCHIVE_UI_ACTIVITY_EVENT_TYPES:
            archive = self.parent()
            if not archive.shell._shutting_down:
                archive._note_archive_ui_activity()
        return False


class ArchiveRuntimeStateMixin:
    def _initialize_archive_renderer_runtime_state(self) -> None:
        self.archive_isolated_renderer_active_package: Optional[Path] = None
        self.archive_isolated_renderer_debug_text = ""
        self.archive_isolated_renderer_package_source = ""


    def _initialize_archive_runtime_state(self) -> None:
        self._initialize_archive_backend_preview_state()
        self._initialize_archive_index_state()
        self._initialize_archive_view_timers()

    def _initialize_archive_backend_preview_state(self) -> None:
        try:
            self.shell._record_runtime_event(
                "archive_backend_client_configured",
                cache_root=str(self.archive_cache_root),
                stored_cache_root=str(self.__dict__.get("archive_cache_root", "")),
            )
        except Exception:
            pass
        self.archive_obsolete_backend_override = os.environ.get("CDMW_ARCHIVE_BACKEND")
        self.archive_obsolete_override_logged = False
        self.archive_backend_failure_dialog = None
        self.archive_open_generation = 0
        self.archive_game_fingerprint_task = None
        self.archive_game_fingerprint_stop = threading.Event()
        self.archive_open_game_fingerprints = None
        self.archive_remote_bridge = None
        self.archive_item_finder_warmup_controller = None
        self.archive_character_finder_warmup_controller = None
        self.archive_remote_query_pending = False
        self.archive_remote_actions_safe = True
        self.archive_remote_total_matches = 0
        self.archive_backend_client = ArchiveBackendClient(
            cache_root=self.archive_cache_root,
            parent=self,
        )
        self.archive_catalogue_service = ArchiveCatalogueService(
            self.archive_backend_client,
            parent=self,
        )
        self.shell.app_context.services.archive_catalogue = self.archive_catalogue_service
        self._archive_backend_close_pending = False
        self.archive_preview_thread: Optional[QThread] = None
        self.archive_preview_worker: Optional[ArchivePreviewWorker] = None
        self.archive_preview_request_id = 0
        self.pending_archive_preview_request: Optional[Tuple[int, Optional[ArchiveEntry], bool]] = None
        self.scheduled_archive_preview_request: Optional[Tuple[int, Optional[ArchiveEntry], bool, bool]] = None
        self.current_archive_preview_result: Optional[ArchivePreviewResult] = None
        self.current_archive_model_texture_references: List[ArchiveModelTextureReference] = []
        self.current_archive_used_by_references: List[ArchiveModelTextureReference] = []
        self.current_archive_asset_family_graph: Optional[AssetFamilyGraph] = None
        self.current_archive_family_member_rows: List[AssetFamilyMember] = []
        self.archive_asset_family_panel_requested = False
        self.archive_asset_family_preferred_width = 420
        self.shell._tree_horizontal_wheel_guards: List[QObject] = []
        self.archive_preview_cache: OrderedDict[str, ArchivePreviewResult] = OrderedDict()
        self.archive_preview_cache_keys: Dict[int, str] = {}
        self.archive_preview_cache_limit = 64
        self.archive_preview_cache_last_miss_reason = ""
        self.archive_preview_cache_last_miss_detail = ""
        self.archive_asset_family_cache: OrderedDict[
            Tuple[str, str, int, int, int],
            # graph, references, whether built from the entry's own prepared set
            Tuple[AssetFamilyGraph, Tuple[ArchiveModelTextureReference, ...], bool],
        ] = OrderedDict()
        self.archive_asset_family_cache_limit = 512
        self.archive_preview_request_started_at: Dict[int, float] = {}
        self.archive_preview_request_phase_timings: Dict[int, Dict[str, float]] = {}
        self.archive_preview_request_sources: Dict[int, str] = {}
        # Counts the re-resolves spent waiting for a worker secondary index that
        # was still building when the preview's dependencies were answered.
        self._archive_preview_secondary_index_retries = 0
        # A remote query can replace the selected row's QModelIndex during the
        # short preview dwell. Keep that transient remap latest-wins instead of
        # publishing it as a dependency failure that needs a manual Refresh.
        self._archive_preview_selection_retry_request_id = 0
        self._archive_preview_selection_retry_attempts = 0
        # One-shot warm-up that pays a package's PAMT index build off the UI
        # thread, before the first preview click has to.
        self.archive_preview_core_prewarm_done = False
        self.archive_preview_core_prewarm_task = None
        self.archive_preview_core_prewarm_stop_event = None
        self._initialize_archive_renderer_runtime_state()
        self.archive_memory_audit_timer = QTimer(self)
        self.archive_memory_audit_timer.setInterval(30000)
        self.archive_memory_audit_timer.timeout.connect(
            lambda: self._record_archive_memory_audit("periodic_idle")
        )
        self.archive_memory_audit_timer.start()
        self.archive_memory_audit_last_log_at = 0.0
        self.archive_preview_core_idle_shutdown_ms = 120000
        self.archive_preview_core_idle_shutdown_count = 0
        self.archive_preview_core_last_activity_at = 0.0
        self.archive_preview_core_idle_shutdown_timer = QTimer(self)
        self.archive_preview_core_idle_shutdown_timer.setSingleShot(True)
        self.archive_preview_core_idle_shutdown_timer.setInterval(self.archive_preview_core_idle_shutdown_ms)
        self.archive_preview_core_idle_shutdown_timer.timeout.connect(self._shutdown_idle_native_preview_core_service)
        self.archive_preview_requested_loose = False
        self.archive_preview_showing_loose = False
        self.archive_preview_last_progress_at = 0.0
        self.archive_preview_last_progress_event = None
        self.archive_preview_storage_info = None
        self.archive_preview_loading_entry = None

    def _initialize_archive_index_state(self) -> None:
        self.archive_entries: List[ArchiveEntry] = []
        self.archive_entries_by_normalized_path: Mapping[str, Sequence[ArchiveEntry]] = {}
        self.archive_entries_by_basename: Mapping[str, Sequence[ArchiveEntry]] = {}
        self.archive_entries_by_extension: Mapping[str, Sequence[ArchiveEntry]] = {}
        self.archive_entries_by_role: Mapping[str, Sequence[ArchiveEntry]] = {}
        self.archive_mesh_entries_by_normalized_path: Mapping[str, Sequence[ArchiveEntry]] = {}
        self.archive_mesh_companion_by_identity: Mapping[object, ArchiveEntry] = {}
        self.archive_character_appearance_swap_cache: Dict[object, Tuple[ArchiveEntry, ...]] = {}
        self.archive_extension_counts: Counter[str] = Counter()
        self.archive_extension_picker_dialog = None
        self.archive_entry_metadata_signature = ""
        self.archive_entry_metadata_sources: Tuple[Tuple[object, object, object], ...] = ()
        self.archive_result_filter_signature: Tuple[object, ...] = ()
        self.archive_name_search_index: Optional[ArchiveNameSearchIndex] = None
        self.archive_item_search_aliases: Dict[str, str] = {}
        self.archive_item_display_names: Dict[str, str] = {}
        self.archive_item_exact_display_names: Dict[str, str] = {}
        self.archive_item_related_display_names: Dict[str, str] = {}
        self.archive_native_derived_cache_ready = False
        self.archive_structure_filter_state = "idle"
        self.archive_browser_row_display_cache: OrderedDict[
            Tuple[str, str, int, bool],
            ArchiveBrowserRowPayload,
        ] = OrderedDict()
        self.archive_browser_row_display_cache_limit = 12000
        self.archive_item_asset_catalog: List[Dict[str, object]] = []
        self.archive_item_icon_pixmap_cache: OrderedDict[
            Tuple[Tuple[str, ...], int, str],
            Tuple[Optional[QPixmap], str],
        ] = OrderedDict()
        self.archive_item_icon_prepared_path_cache: OrderedDict[
            Tuple[Tuple[str, ...], str],
            Tuple[str, str],
        ] = OrderedDict()
        self.archive_item_icon_negative_cache: OrderedDict[
            Tuple[Tuple[str, ...], str],
            Tuple[float, str],
        ] = OrderedDict()
        self.archive_asset_catalog_fallback_icon_cache: OrderedDict[Tuple[str, str], QIcon] = OrderedDict()
        self.archive_item_icon_prepared_callbacks: List[Callable[[Tuple[Tuple[str, ...], str]], None]] = []
        self.archive_item_icon_preload_queue: List[Dict[str, object]] = []
        self.archive_item_icon_preload_next_index = 0
        self.archive_item_icon_visible_warmup_remaining = 0
        self.archive_item_icon_warmup_user_visible = False
        self.archive_item_icon_pixmap_cache_limit = 1200
        self.archive_item_icon_prepared_cache_limit = 1800
        self.archive_item_icon_warmup_thread: Optional[QThread] = None
        self.archive_item_icon_warmup_worker: Optional[ArchiveItemIconWarmupWorker] = None
        self.archive_item_icon_priority_queue: List[Dict[str, object]] = []
        self.archive_item_icon_priority_thread: Optional[QThread] = None
        self.archive_item_icon_priority_worker: Optional[ArchiveItemIconWarmupWorker] = None
        self.archive_item_icon_warmup_generation = 0
        self.archive_active_asset_catalog_scope: str = ""
        self.archive_sidecar_entries_by_texture_path: Dict[str, List[ArchiveEntry]] = {}
        self.archive_sidecar_entries_by_texture_basename: Dict[str, List[ArchiveEntry]] = {}
        self.archive_sidecar_generation = 0
        self.archive_filtered_entries: List[ArchiveEntry] = []
        self.archive_filtered_dds_count = 0
        self.archive_filters_dirty = False
        self.archive_filter_requested_signature: Tuple[object, ...] = ()
        self.archive_controls_scroll_filter_anchor: Optional[int] = None
        self.archive_tree_sort_column = -1
        self.archive_tree_sort_order = "asc"
        self.archive_browser_refresh_pending = False
        self.archive_startup_autoload_defer_preview = False
        self.archive_startup_saved_filter_apply_pending = False
        self.archive_startup_saved_filter_state: Dict[str, object] = {}
        self.archive_startup_saved_filter_wait_logged = False
        self.archive_startup_hold_until_ready = False
        self.archive_startup_index_warmup_required = False
        self.archive_browser_preload_state = "idle"
        self.archive_browser_render_signature: Tuple[object, ...] = ()
        self.archive_browser_first_visible_paint_done = False
        self.archive_browser_first_visible_started_at = 0.0
        self.archive_browser_first_visible_painted_at = 0.0
        self.archive_browser_ready_at = 0.0
        self.archive_browser_render_started_at = 0.0
        self.archive_browser_render_reason = ""
        self.archive_context_menu_selection_suppressed = False
        self.archive_deferred_background_start_pending = False
        self.archive_item_icon_preload_pending_after_ready = False
        self._activate_archive_browser_on_scan_complete = True
        self.archive_tree_child_folders: Dict[Tuple[str, ...], List[Tuple[str, Tuple[str, ...]]]] = {}
        self.archive_tree_direct_files: Dict[Tuple[str, ...], List[int]] = {}
        self.archive_tree_folder_entry_indexes: Dict[Tuple[str, ...], List[int]] = {}
        self.archive_tree_folder_preview_stats: Dict[Tuple[str, ...], Tuple[int, int, int]] = {}
        self.archive_tree_category_entry_indexes: Dict[str, List[int]] = {}
        self.archive_tree_index_ready = False
        self.archive_tree_flat_render_limit = 5_000
        self.archive_browser_warmup_pending = False
        self.archive_browser_warmup_completion_text = ""

    def _initialize_archive_view_timers(self) -> None:
        self.archive_preview_loading_started_at = 0.0
        self.archive_preview_loading_request_id = 0
        self.archive_preview_loading_stall_reported = False
        self.archive_preview_loading_entry_name = ""
        self.archive_preview_loading_loose = False
        self.archive_preview_quick_result_active = False
        self.archive_preview_loading_reuses_surface = False
        self.archive_preview_surface_identity_shown = ""
        self.pending_archive_texture_reference_update: Optional[
            Tuple[int, Tuple[ArchiveModelTextureReference, ...], Optional[AssetFamilyGraph]]
        ] = None
        self.archive_structure_filter_pending_value = ""
        self.archive_structure_filter_children: Dict[str, List[Tuple[str, int]]] = {}
        self.archive_structure_filter_combos: List[QComboBox] = []
        self.rebuilding_archive_structure_filters = False
        self.archive_preview_zoom_factor = 1.0
        self.archive_preview_fit_to_view = True
        self.archive_d3d11_view_state: Dict[str, object] = {}
        self.archive_d3d11_has_view_state = False
        self.archive_d3d11_pending_view_state: Dict[str, object] = {}
        self.archive_d3d11_active_model_key = ""
        self.archive_d3d11_pending_model_key = ""
        self.archive_ui_activity_until = 0.0
        self.archive_ui_activity_timer = QTimer(self)
        self.archive_ui_activity_timer.setSingleShot(True)
        self.archive_ui_activity_timer.timeout.connect(self._clear_archive_ui_activity)
        self.archive_ui_activity_filter = _ArchiveUiActivityFilter(self)
        install_app_event_filter(
            QApplication.instance(), self.archive_ui_activity_filter, ARCHIVE_UI_ACTIVITY_EVENT_TYPES
        )
        self.archive_preview_debounce_timer = QTimer(self)
        self.archive_preview_debounce_timer.setSingleShot(True)
        self.archive_preview_debounce_timer.setInterval(90)
        self.archive_preview_debounce_timer.timeout.connect(self._flush_scheduled_archive_preview_request)
        self.archive_preview_loading_timer = QTimer(self)
        self.archive_preview_loading_timer.setInterval(250)
        self.archive_preview_loading_timer.timeout.connect(self._update_archive_preview_loading_indicator)
        self.model_preview_refresh_timer = QTimer(self)
        self.model_preview_refresh_timer.setSingleShot(True)
        self.model_preview_refresh_timer.setInterval(260)
        self.model_preview_refresh_timer.timeout.connect(self._refresh_current_model_preview_assets)
        self.archive_selection_state_timer = QTimer(self)
        self.archive_selection_state_timer.setSingleShot(True)
        self.archive_selection_state_timer.setInterval(30)
        self.archive_selection_state_timer.timeout.connect(self._update_archive_selection_state)
        self.archive_texture_reference_update_timer = QTimer(self)
        self.archive_texture_reference_update_timer.setSingleShot(True)
        self.archive_texture_reference_update_timer.setInterval(16)
        self.archive_texture_reference_update_timer.timeout.connect(self._flush_archive_texture_reference_update)
        self.archive_item_icon_preload_timer = QTimer(self)
        self.archive_item_icon_preload_timer.setSingleShot(True)
        self.archive_item_icon_preload_timer.setInterval(0)
        self.archive_item_icon_preload_timer.timeout.connect(self._continue_archive_asset_catalog_icon_preload)
        self._dashboard_last_result_text = "No workflow results yet."
