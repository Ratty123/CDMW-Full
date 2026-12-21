"""Startup-owned catalogue and icon warmup for the remote Item Finder."""

from __future__ import annotations

from collections import OrderedDict, deque
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
import threading
import time
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QThread, QTimer, Qt, Signal, Slot
from PySide6.QtGui import QImage

from cdmw.domain.archives.catalogue import ArchiveSessionHandle
from cdmw.domain.archives.item_catalogue import (
    BuildNameIndexResult,
    ItemCatalogSearchRequest,
    ItemCatalogSearchResult,
    ItemIconBatchRequest,
    ItemIconBatchResult,
    migrate_legacy_item_catalogue_filter,
)

if TYPE_CHECKING:
    from cdmw.workers.archive_item_finder_workers import ArchiveItemThumbnailWorker


_INITIAL_PAGE_SIZE = 72
_CATALOGUE_PAGE_SIZE = 256
_VISIBLE_ICON_BATCH_SIZE = 24
_BACKGROUND_ICON_BATCH_SIZE = 8
_MEMORY_ICON_LIMIT = 96
_SEARCH_CACHE_LIMIT = 4
# How long the item-name build waits for an idle moment before it starts anyway.
_BUILD_START_PATIENCE_SECONDS = 10.0


@dataclass(frozen=True, slots=True)
class _WarmupRequest:
    kind: str
    generation: int
    item_ids: tuple[int, ...] = ()
    page_start: int = 0


@dataclass(frozen=True, slots=True)
class _WarmupThread:
    worker: ArchiveItemThumbnailWorker
    generation: int
    item_ids: tuple[int, ...]
    paused: bool = False


class RemoteItemFinderWarmupController(QObject):
    """Prewarm the saved Finder page, then its durable icon cache while idle."""

    iconsReady = Signal(str, object)
    iconsFailed = Signal(str, object)
    catalogueFailed = Signal(object)
    catalogueReady = Signal()
    # The worker attaches item names to rows as it serves them, so rows fetched
    # before the name index landed show none. Emitted once per built index with
    # its session id, for the Archive Browser to fetch its loaded rows again.
    itemNamesReady = Signal(str)
    delayNotice = Signal(str)

    def __init__(
        self,
        service: object,
        settings: object | None,
        *,
        background_allowed: Callable[[], bool] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._settings = settings
        self._background_allowed = background_allowed
        self._closing = False
        self._generation = 0
        self._session_id = ""
        self._fingerprint = ""
        self._ui_generation = 0
        self._state = "idle"
        self._scheduled_at = 0.0
        self._failed_operation = None
        self._catalogue_ready = False
        self._initial_search_complete = False
        self._enumeration_page_start = 0
        self._enumeration_done = False
        self._requests: dict[str, _WarmupRequest] = {}
        self._threads: dict[QThread, _WarmupThread] = {}
        self._pending_icons: deque[int] = deque()
        self._pending_icon_ids: set[int] = set()
        self._inflight_icon_ids: set[int] = set()
        self._priority_icon_ids: set[int] = set()
        self._startup_item_ids: set[int] = set()
        self._processed_icon_ids: set[int] = set()
        self._failed_icon_ids: set[int] = set()
        self._startup_icon_cache: OrderedDict[int, tuple[str, QImage]] = OrderedDict()
        self._icon_cache: OrderedDict[int, tuple[str, QImage]] = OrderedDict()
        self._search_cache: OrderedDict[ItemCatalogSearchRequest, ItemCatalogSearchResult] = OrderedDict()
        self._item_names_lock = threading.Lock()
        self._item_display_names: dict[str, str] = {}
        self._initial_request: ItemCatalogSearchRequest | None = None
        self._continue_timer = QTimer(self)
        self._continue_timer.setSingleShot(True)
        self._background_paused = False
        self._continue_timer.timeout.connect(self._continue_warmup)
        service.result_ready.connect(self._handle_result)
        service.request_failed.connect(self._handle_failure)
        service.request_cancelled.connect(self._handle_cancelled)
        if hasattr(service, "session_published"):
            service.session_published.connect(self._handle_session_published)
        if hasattr(service, "operation_delayed"):
            service.operation_delayed.connect(self._handle_delay_notice)

    @property
    def session_id(self) -> str:
        return self._session_id

    @Slot(object)
    def _handle_session_published(self, session: object) -> None:
        if self._closing or not isinstance(session, ArchiveSessionHandle):
            return
        parent = self.parent()
        bridge = getattr(parent, "archive_remote_bridge", None)
        controller = getattr(bridge, "controller", None)
        ui_generation = int(getattr(controller, "generation", self._ui_generation) or self._ui_generation)
        self.start(session, ui_generation=ui_generation)

    def start(self, session: ArchiveSessionHandle, *, ui_generation: int) -> None:
        if self._closing:
            return
        same_session = (
            self._session_id == session.session_id
            and self._fingerprint == session.fingerprint
        )
        self._ui_generation = max(self._ui_generation, int(ui_generation))
        resolver = getattr(self._service, "session", None)
        previous = resolver(self._session_id) if callable(resolver) and self._session_id else None
        recovered_session = previous is not None and previous.session_id == session.session_id
        if (
            (same_session or recovered_session)
            and self._fingerprint == session.fingerprint
            and self._state not in {"idle", "failed"}
        ):
            self._session_id = session.session_id
            if self._initial_request is not None:
                self._initial_request = replace(self._initial_request, session_id=session.session_id)
            if self._state == "scheduled" and not self._requests and not self._threads:
                self._schedule_continue(0)
            return
        self.invalidate()
        self._session_id = session.session_id
        self._fingerprint = session.fingerprint
        self._ui_generation = int(ui_generation)
        self._state = "scheduled"
        self._scheduled_at = time.monotonic()
        self._initial_request = self._saved_search_request(session.session_id)
        self._continue_timer.start(0)

    def invalidate(self) -> None:
        self._generation += 1
        self._continue_timer.stop()
        for request_id in tuple(self._requests):
            try:
                self._service.cancel(request_id)
            except Exception:
                pass
        self._requests.clear()
        if self._failed_operation is not None:
            self._service.cancel(self._failed_operation[0])
        self._failed_operation = None
        for handle in tuple(self._threads.values()):
            handle.worker.stop()
        self._session_id = ""
        self._fingerprint = ""
        self._state = "idle"
        self._catalogue_ready = False
        self._initial_search_complete = False
        self._enumeration_page_start = 0
        self._enumeration_done = False
        self._pending_icons.clear()
        self._pending_icon_ids.clear()
        self._inflight_icon_ids.clear()
        self._priority_icon_ids.clear()
        self._startup_item_ids.clear()
        self._processed_icon_ids.clear()
        self._failed_icon_ids.clear()
        self._startup_icon_cache.clear()
        self._icon_cache.clear()
        self._search_cache.clear()
        with self._item_names_lock:
            self._item_display_names.clear()
        self._initial_request = None

    def request_shutdown(self) -> None:
        if self._closing:
            return
        self._closing = True
        self.invalidate()

    def pause_background(self) -> None:
        if self._closing or self._background_paused:
            return
        self._background_paused = True
        # Only explicit Finder requests may continue during user activity.
        # Cancelled warmup IDs remain queued, rather than becoming failed icons.
        for request_id, request in tuple(self._requests.items()):
            if request.kind == "icons" and self._priority_icon_ids.intersection(request.item_ids):
                continue
            if request.kind == "build":
                # The item-name build runs in the archive worker, not on Python's
                # lock, and a cancelled cold build throws its work away. Cancelling
                # it on every scroll or settings save could keep the Item Name
                # column empty for as long as the user kept working.
                continue
            self._requests.pop(request_id)
            self._service.cancel(request_id)
            if request.kind == "icons":
                self._inflight_icon_ids.difference_update(request.item_ids)
                self._queue_icon_ids(request.item_ids, priority=False)
        for thread, handle in tuple(self._threads.items()):
            if not self._priority_icon_ids.intersection(handle.item_ids):
                self._threads[thread] = replace(handle, paused=True)
                handle.worker.stop()

    def resume_background(self) -> None:
        self._background_paused = False
        if not self._closing and self._session_id:
            self._schedule_continue(0)

    def iter_shutdown_workers(self) -> Iterator[tuple[str, QThread, ArchiveItemThumbnailWorker]]:
        for thread, handle in tuple(self._threads.items()):
            yield "archive_item_finder_warmup", thread, handle.worker

    def cached_search(self, request: ItemCatalogSearchRequest) -> ItemCatalogSearchResult | None:
        if request.session_id != self._session_id:
            return None
        result = self._search_cache.get(request)
        if result is not None:
            self._search_cache.move_to_end(request)
        return result

    def cached_icons(
        self,
        session_id: str,
        item_ids: Sequence[int],
    ) -> dict[int, tuple[str, QImage]]:
        if str(session_id) != self._session_id:
            return {}
        result: dict[int, tuple[str, QImage]] = {}
        for raw_item_id in item_ids:
            item_id = int(raw_item_id)
            cached = self._startup_icon_cache.get(item_id)
            if cached is None:
                cached = self._icon_cache.get(item_id)
                if cached is not None:
                    self._icon_cache.move_to_end(item_id)
            if cached is not None:
                result[item_id] = cached
        return result

    def prioritize_icons(self, session_id: str, item_ids: Sequence[int]) -> tuple[int, ...]:
        if (
            self._closing
            or str(session_id) != self._session_id
            or not self._catalogue_ready
        ):
            return ()
        accepted: list[int] = []
        to_queue: list[int] = []
        for raw_item_id in item_ids:
            item_id = int(raw_item_id)
            if item_id in self._failed_icon_ids:
                continue
            accepted.append(item_id)
            if self._cached_icon(item_id) is not None:
                continue
            if item_id in self._pending_icon_ids or item_id in self._inflight_icon_ids:
                self._priority_icon_ids.add(item_id)
                continue
            to_queue.append(item_id)
        self._queue_icon_ids(to_queue, priority=True, allow_processed=True)
        if accepted:
            self._schedule_continue(0)
        return tuple(accepted)

    def _saved_search_request(self, session_id: str) -> ItemCatalogSearchRequest:
        category, group = migrate_legacy_item_catalogue_filter(
            self._setting("ui/item_finder_category"),
            self._setting("ui/item_finder_group"),
        )
        try:
            page_start = max(0, int(self._setting("ui/item_finder_page_start") or 0))
        except ValueError:
            page_start = 0
        return ItemCatalogSearchRequest(
            session_id,
            query=self._setting("ui/item_finder_search_text"),
            category=category,
            group=group,
            page_start=page_start,
            page_size=_INITIAL_PAGE_SIZE,
            only_dlc=self._setting("ui/item_finder_only_dlc").lower() in ("true", "1"),
            hide_unequippable=self._setting("ui/item_finder_hide_unequippable").lower() in ("true", "1"),
            armor_fit=self._setting("ui/item_finder_armor_fit"),
        )

    def _setting(self, key: str) -> str:
        if self._settings is None:
            return ""
        try:
            return str(self._settings.value(key, "") or "").strip()
        except Exception:
            return ""

    def _schedule_continue(self, delay_ms: int) -> None:
        if self._closing or not self._session_id:
            return
        if not self._continue_timer.isActive() or int(delay_ms) == 0:
            self._continue_timer.start(max(0, int(delay_ms)))

    @Slot()
    def _continue_warmup(self) -> None:
        if self._closing or not self._session_id or self._requests or self._threads:
            return
        if self._state == "scheduled":
            waited = time.monotonic() - self._scheduled_at
            if not self._background_work_allowed() and waited < _BUILD_START_PATIENCE_SECONDS:
                # The build runs in the archive worker, so it only waits for a quiet
                # moment for a while; steady scrolling must not hold back item names.
                self._schedule_continue(250)
                return
            self._start_catalogue_build()
            return
        priority_pending = any(item_id in self._priority_icon_ids for item_id in self._pending_icons)
        if self._pending_icons:
            if not priority_pending and not self._background_work_allowed():
                self._schedule_continue(250)
                return
            self._start_icon_batch(priority=priority_pending)
            return
        if not self._initial_search_complete and self._catalogue_ready:
            if self._failed_operation is not None or self._state in {"failed", "idle"}:
                return
            if not self._background_work_allowed():
                self._schedule_continue(250)
                return
            self._start_initial_search()
            return
        if not self._initial_search_complete or self._enumeration_done:
            if self._enumeration_done:
                self._state = "ready"
            return
        if not self._background_work_allowed():
            self._schedule_continue(250)
            return
        self._start_catalogue_page()

    def _background_work_allowed(self) -> bool:
        if self._background_paused:
            return False
        if self._background_allowed is None:
            return True
        try:
            if bool(self._background_allowed()):
                return True
        except Exception:
            return True
        parent = self.parent()
        fallback = getattr(parent, "_archive_finder_warmup_allowed", None)
        default_gate = getattr(parent, "_archive_browser_background_work_allowed", None)
        if callable(fallback) and self._background_allowed == default_gate:
            try:
                return bool(fallback())
            except Exception:
                return False
        return False

    def _start_catalogue_build(self) -> None:
        try:
            request_id = self._service.build_name_index(
                self._session_id,
                ui_generation=self._ui_generation,
            )
        except Exception as error:
            self._state = "failed"
            self.catalogueFailed.emit(error)
            return
        self._state = "building"
        self._requests[request_id] = _WarmupRequest("build", self._generation)

    def _start_initial_search(self) -> None:
        request = self._initial_request
        if request is None:
            self._state = "failed"
            return
        try:
            request_id = self._service.search_item_catalog(
                request,
                ui_generation=self._ui_generation,
            )
        except Exception as error:
            self._state = "failed"
            self.catalogueFailed.emit(error)
            return
        self._state = "initial_search"
        self._requests[request_id] = _WarmupRequest("initial_search", self._generation)

    def _start_catalogue_page(self) -> None:
        page_start = self._enumeration_page_start
        request = ItemCatalogSearchRequest(
            self._session_id,
            page_start=page_start,
            page_size=_CATALOGUE_PAGE_SIZE,
        )
        try:
            request_id = self._service.search_item_catalog(
                request,
                ui_generation=self._ui_generation,
            )
        except Exception:
            self._enumeration_done = True
            self._state = "ready"
            return
        self._state = "catalogue_scan"
        self._requests[request_id] = _WarmupRequest(
            "catalogue_page",
            self._generation,
            page_start=page_start,
        )

    def _start_icon_batch(self, *, priority: bool) -> None:
        batch_size = _VISIBLE_ICON_BATCH_SIZE if priority else _BACKGROUND_ICON_BATCH_SIZE
        batch = self._take_icon_batch(batch_size, priority=priority)
        if not batch:
            self._schedule_continue(0)
            return
        self._inflight_icon_ids.update(batch)
        try:
            request_id = self._service.load_item_icons(
                ItemIconBatchRequest(self._session_id, batch, thumbnail_size=120),
                ui_generation=self._ui_generation,
            )
        except Exception:
            self._inflight_icon_ids.difference_update(batch)
            self._mark_icons_failed(batch)
            self._schedule_continue(80)
            return
        self._state = "icon_warmup"
        self._requests[request_id] = _WarmupRequest(
            "icons",
            self._generation,
            item_ids=batch,
        )

    def _take_icon_batch(self, limit: int, *, priority: bool) -> tuple[int, ...]:
        pending = list(self._pending_icons)
        if priority:
            selected = [item_id for item_id in pending if item_id in self._priority_icon_ids][:limit]
        else:
            selected = pending[:limit]
        if not selected:
            return ()
        selected_set = set(selected)
        self._pending_icons = deque(item_id for item_id in pending if item_id not in selected_set)
        self._pending_icon_ids.difference_update(selected_set)
        return tuple(selected)

    def _queue_icon_ids(
        self,
        item_ids: Sequence[int],
        *,
        priority: bool,
        allow_processed: bool = False,
    ) -> None:
        ordered: list[int] = []
        seen: set[int] = set()
        for raw_item_id in item_ids:
            item_id = int(raw_item_id)
            if item_id in seen or item_id in self._failed_icon_ids:
                continue
            seen.add(item_id)
            if not allow_processed and item_id in self._processed_icon_ids:
                continue
            if self._cached_icon(item_id) is not None or item_id in self._inflight_icon_ids:
                if priority:
                    self._priority_icon_ids.add(item_id)
                continue
            ordered.append(item_id)
        if not ordered:
            return
        if priority:
            self._priority_icon_ids.update(ordered)
            requested = set(ordered)
            retained = [item_id for item_id in self._pending_icons if item_id not in requested]
            self._pending_icons = deque((*ordered, *retained))
            self._pending_icon_ids.update(ordered)
            return
        for item_id in ordered:
            if item_id in self._pending_icon_ids:
                continue
            self._pending_icons.append(item_id)
            self._pending_icon_ids.add(item_id)

    @Slot(str, str, object)
    def _handle_result(self, request_id: str, _operation: str, result: object) -> None:
        tracked = self._requests.pop(request_id, None)
        if tracked is None or tracked.generation != self._generation or self._closing:
            return
        result_session = getattr(result, "session_id", self._session_id)
        if result_session != self._session_id:
            resolver = getattr(self._service, "session", None)
            recovered = resolver(result_session) if callable(resolver) else None
            if recovered is None or recovered.fingerprint != self._fingerprint:
                return
            self._session_id = recovered.session_id
            if self._initial_request is not None:
                self._initial_request = replace(self._initial_request, session_id=recovered.session_id)
        if tracked.kind == "build" and isinstance(result, BuildNameIndexResult):
            if result.session_id != self._session_id:
                return
            if not result.available:
                from cdmw.domain.archives.catalogue_operations import ArchiveBackendError
                self._failed_operation = (request_id, tracked)
                self._state = "failed"
                self.catalogueFailed.emit(ArchiveBackendError("item_names_unavailable", result.warning or "Item-name indexing did not produce an available catalogue."))
                return
            self._catalogue_ready = True
            self.catalogueReady.emit()
            self.itemNamesReady.emit(self._session_id)
            self._schedule_continue(0)
            return
        if tracked.kind in {"initial_search", "catalogue_page"} and isinstance(result, ItemCatalogSearchResult):
            if result.session_id != self._session_id:
                self._state = "failed"
                return
            self.catalogueReady.emit()
            if tracked.kind == "initial_search":
                self._publish_initial_search(result)
            else:
                self._publish_catalogue_page(result, tracked.page_start)
            return
        if tracked.kind == "icons" and isinstance(result, ItemIconBatchResult):
            self._publish_icon_sources(result, tracked.item_ids)
            return
        self._handle_tracked_failure(tracked)

    def _record_item_display_names(self, items: Sequence[object]) -> None:
        updates: dict[str, str] = {}
        for row in items or ():
            disp = str(getattr(row, "display_name", "") or "").strip()
            if not disp:
                continue
            for stem in getattr(row, "model_stems", ()) or ():
                key = str(stem or "").replace("\\", "/").strip("/").lower()
                if key:
                    updates[key] = disp
            for pac in getattr(row, "pac_files", ()) or ():
                raw = str(pac or "").replace("\\", "/").strip("/").lower()
                if raw:
                    updates[raw] = disp
                    stem_key = PurePosixPath(raw).stem
                    if stem_key:
                        updates[stem_key] = disp
        if updates:
            with self._item_names_lock:
                self._item_display_names.update(updates)

    def item_display_names_snapshot(self) -> dict[str, str]:
        with self._item_names_lock:
            return dict(self._item_display_names)

    def _publish_initial_search(self, result: ItemCatalogSearchResult) -> None:
        self._record_item_display_names(result.items)
        request = self._initial_request
        if request is not None:
            self._remember_search(request, result)
        self._initial_search_complete = True
        self._enumeration_page_start = 0
        initial_ids = tuple(row.item_id for row in result.items if row.icon_paths)
        self._startup_item_ids.update(initial_ids)
        self._queue_icon_ids(initial_ids, priority=False)
        self._schedule_continue(0)

    def _publish_catalogue_page(self, result: ItemCatalogSearchResult, page_start: int) -> None:
        self._record_item_display_names(result.items)
        if page_start == 0:
            self._remember_search(
                ItemCatalogSearchRequest(
                    self._session_id,
                    page_start=0,
                    page_size=_CATALOGUE_PAGE_SIZE,
                ),
                result,
            )
        self._queue_icon_ids(
            tuple(row.item_id for row in result.items if row.icon_paths),
            priority=False,
        )
        next_start = page_start + len(result.items)
        if not result.items or next_start >= result.total_matches:
            self._enumeration_done = True
        else:
            self._enumeration_page_start = next_start
        self._schedule_continue(80)

    def _publish_icon_sources(self, result: ItemIconBatchResult, requested_ids: tuple[int, ...]) -> None:
        if result.session_id != self._session_id:
            self._inflight_icon_ids.difference_update(requested_ids)
            self._mark_icons_failed(requested_ids)
            self._schedule_continue(80)
            return
        returned = {item.item_id: item for item in result.items}
        sources: dict[int, str] = {}
        failed: list[int] = []
        for item_id in requested_ids:
            item = returned.get(item_id)
            source = (item.png_path or item.source_path) if item is not None else None
            if source:
                sources[item_id] = source
            else:
                failed.append(item_id)
        if failed:
            self._inflight_icon_ids.difference_update(failed)
            self._mark_icons_failed(failed)
        if not sources:
            self._schedule_continue(80)
            return
        if not self._priority_icon_ids.intersection(sources) and not self._background_work_allowed():
            self._inflight_icon_ids.difference_update(sources)
            self._queue_icon_ids(tuple(sources), priority=False)
            self._schedule_continue(600)
            return
        self._start_decode_worker(sources, requested_ids=tuple(sources))

    def _start_decode_worker(self, sources: dict[int, str], *, requested_ids: tuple[int, ...]) -> None:
        from cdmw.workers.archive_item_finder_workers import ArchiveItemThumbnailWorker

        thread = QThread(self)
        thread.setObjectName("remote_item_finder_icon_warmup")
        worker = ArchiveItemThumbnailWorker(
            self._generation,
            sources,
            self.thread(),
            max_dimension=120,
        )
        worker.moveToThread(thread)
        self._threads[thread] = _WarmupThread(worker, self._generation, requested_ids)
        thread.started.connect(worker.run)
        worker.icon_ready.connect(self._handle_icon_ready)
        worker.icon_failed.connect(self._handle_icon_failed)
        worker.finished.connect(thread.quit)
        from cdmw.workers.thread_lifetime import release_worker_after_thread
        release_worker_after_thread(thread, worker)
        thread.finished.connect(self._handle_thread_finished, Qt.QueuedConnection)
        try:
            thread.start(QThread.LowPriority)
        except Exception:
            thread.start()

    @Slot(int, int, str, object)
    def _handle_icon_ready(self, generation: int, item_id: int, path: str, image: object) -> None:
        if (
            generation != self._generation
            or self._closing
            or not isinstance(image, QImage)
            or image.isNull()
        ):
            return
        item_id = int(item_id)
        self._cache_icon(item_id, str(path), image)
        self._processed_icon_ids.add(item_id)
        self._failed_icon_ids.discard(item_id)
        self._priority_icon_ids.discard(item_id)
        self._inflight_icon_ids.discard(item_id)
        self.iconsReady.emit(self._session_id, (item_id,))

    @Slot(int, int, str)
    def _handle_icon_failed(self, generation: int, item_id: int, _message: str) -> None:
        if generation != self._generation or self._closing:
            return
        self._inflight_icon_ids.discard(int(item_id))
        self._mark_icons_failed((int(item_id),))

    def _handle_thread_finished(self) -> None:
        thread = self.sender()
        if isinstance(thread, QThread):
            self._cleanup_thread(thread)

    def _cleanup_thread(self, thread: QThread) -> None:
        if not thread.wait(0):
            QTimer.singleShot(1, lambda thread=thread: self._cleanup_thread(thread))
            return
        handle = self._threads.pop(thread, None)
        thread.deleteLater()
        if handle is None:
            return
        if handle.generation == self._generation and not self._closing:
            remaining = tuple(item_id for item_id in handle.item_ids if item_id in self._inflight_icon_ids)
            self._inflight_icon_ids.difference_update(remaining)
            if remaining:
                if handle.paused:
                    self._queue_icon_ids(remaining, priority=False)
                else:
                    self._mark_icons_failed(remaining)
        if not self._threads and not self._closing:
            self._schedule_continue(40)

    def _cache_icon(self, item_id: int, path: str, image: QImage) -> None:
        cache = self._startup_icon_cache if item_id in self._startup_item_ids else self._icon_cache
        cache[item_id] = (path, image)
        cache.move_to_end(item_id)
        limit = _INITIAL_PAGE_SIZE if cache is self._startup_icon_cache else _MEMORY_ICON_LIMIT
        while len(cache) > limit:
            cache.popitem(last=False)

    def _cached_icon(self, item_id: int) -> tuple[str, QImage] | None:
        cached = self._startup_icon_cache.get(item_id)
        if cached is not None:
            return cached
        cached = self._icon_cache.get(item_id)
        if cached is not None:
            self._icon_cache.move_to_end(item_id)
        return cached

    def _remember_search(
        self,
        request: ItemCatalogSearchRequest,
        result: ItemCatalogSearchResult,
    ) -> None:
        self._search_cache[request] = result
        self._search_cache.move_to_end(request)
        while len(self._search_cache) > _SEARCH_CACHE_LIMIT:
            self._search_cache.popitem(last=False)

    def retry_failed_operation(self) -> bool:
        if self._closing or self._failed_operation is None:
            return False
        old_id, tracked = self._failed_operation
        if tracked.generation != self._generation:
            return False
        try:
            request_id = self._service.retry_failed(old_id)
        except Exception as error:
            self.catalogueFailed.emit(error)
            return False
        self._requests[request_id] = tracked
        self._state = "building" if tracked.kind == "build" else "initial_search"
        if tracked.kind == "catalogue_page":
            self._enumeration_done = False
        self._failed_operation = None
        return True

    def _handle_delay_notice(self, request_id: str, stage: str, elapsed: float) -> None:
        tracked = self._requests.get(request_id)
        if tracked is not None and tracked.generation == self._generation and not self._closing:
            self.delayNotice.emit(f"Item-name indexing: {stage}. Elapsed: {elapsed:.0f} seconds.")

    @Slot(str, object)
    def _handle_failure(self, request_id: str, error: object) -> None:
        tracked = self._requests.pop(request_id, None)
        if tracked is not None and tracked.generation == self._generation and not self._closing:
            if tracked.kind != "icons":
                self._failed_operation = (request_id, tracked)
                self.catalogueFailed.emit(error)
            self._handle_tracked_failure(tracked)

    @Slot(str)
    def _handle_cancelled(self, request_id: str) -> None:
        tracked = self._requests.pop(request_id, None)
        if tracked is not None and tracked.generation == self._generation and not self._closing:
            self._state = "idle"

    def _handle_tracked_failure(self, tracked: _WarmupRequest) -> None:
        if tracked.kind == "icons":
            self._inflight_icon_ids.difference_update(tracked.item_ids)
            self._mark_icons_failed(tracked.item_ids)
            self._schedule_continue(250)
        elif tracked.kind == "catalogue_page":
            self._enumeration_done = True
            self._state = "ready"
        else:
            self._state = "failed"

    def _mark_icons_failed(self, item_ids: Sequence[int]) -> None:
        failed = tuple(dict.fromkeys(int(item_id) for item_id in item_ids))
        if not failed:
            return
        self._failed_icon_ids.update(failed)
        self._processed_icon_ids.update(failed)
        self._priority_icon_ids.difference_update(failed)
        self.iconsFailed.emit(self._session_id, failed)


__all__ = ["RemoteItemFinderWarmupController"]
