from __future__ import annotations

from dataclasses import replace
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Signal, QTimer
from PySide6.QtWidgets import QApplication

from cdmw.domain.archives.catalogue import (
    ArchiveChildNode,
    ArchiveChildrenResult,
    ArchiveDurableIdentity,
    ArchiveEntryDto,
    ArchiveEntryRole,
    ArchiveFacet,
    ArchiveFacetsResult,
    ArchiveLookupResult,
    ArchivePage,
    ArchiveQuery,
    ArchiveQueryHandle,
    ArchiveSessionHandle,
    ArchiveViewMode,
)
from cdmw.ui.archive_browser.remote_controller import ArchiveRemoteCatalogueController
from cdmw.ui.archive_browser.remote_model import RemoteArchiveBrowserModel


_APPLICATION: QApplication | None = None


def _app() -> QApplication:
    global _APPLICATION
    _APPLICATION = QApplication.instance() or QApplication([])
    return _APPLICATION


def _drain_events() -> None:
    app = _app()
    for _ in range(5):
        app.processEvents()


def _session(identifier: str = "session-a", fingerprint: str = "fingerprint-a") -> ArchiveSessionHandle:
    return ArchiveSessionHandle(identifier, "C:/game", fingerprint, 2_000, 2, True)


def _entry(entry_id: int, *, session: str = "session-a", path: str | None = None) -> ArchiveEntryDto:
    resolved = path or f"character/model/file_{entry_id}.pac"
    return ArchiveEntryDto(
        session,
        entry_id,
        ArchiveDurableIdentity(resolved.casefold(), "0009/0.pamt", 0, entry_id * 10),
        resolved,
        "C:/game/0009/0.pamt",
        "C:/game/0009/0.paz",
        0,
        entry_id * 10,
        10,
        20,
        1,
        Path(resolved).suffix,
        "0009/0.pamt",
        ArchiveEntryRole.MODEL,
        "model_mesh_physics",
        True,
    )


class _FakeCatalogueService(QObject):
    result_ready = Signal(str, str, object)
    batch_ready = Signal(str, str, object)
    request_failed = Signal(str, object)
    request_cancelled = Signal(str)
    progress = Signal(str, object)

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[tuple[str, str, object, int]] = []
        self.cancelled: list[str] = []
        self._counter = 0
        self._sessions: dict[str, ArchiveSessionHandle] = {}
        self.current_session: ArchiveSessionHandle | None = None

    def _request(self, kind: str, payload: object, generation: int) -> str:
        self._counter += 1
        request_id = f"{kind}-{self._counter}"
        self.calls.append((request_id, kind, payload, generation))
        return request_id

    def open_archive(self, request, *, ui_generation: int) -> str:
        return self._request("open_archive", request, ui_generation)

    def create_query(self, request, *, ui_generation: int) -> str:
        return self._request("create_query", request, ui_generation)

    def fetch_page(self, request, *, ui_generation: int) -> str:
        return self._request("fetch_page", request, ui_generation)

    def fetch_children(self, request, *, ui_generation: int) -> str:
        return self._request("fetch_children", request, ui_generation)

    def fetch_structure_children(self, session_id: str, request, *, ui_generation: int) -> str:
        return self._request("fetch_structure_children", (session_id, request), ui_generation)

    def facets(self, session_id: str, *, ui_generation: int, query_id: str = "") -> str:
        return self._request("facets", (session_id, query_id) if query_id else session_id, ui_generation)

    def resolve_entries(self, request, *, ui_generation: int) -> str:
        return self._request("resolve_entries", request, ui_generation)

    def cancel(self, request_id: str) -> bool:
        self.cancelled.append(request_id)
        self.request_cancelled.emit(request_id)
        return True

    def session(self, session_id: str) -> ArchiveSessionHandle | None:
        return self._sessions.get(session_id)

    @staticmethod
    def compatibility_entry(entry: ArchiveEntryDto) -> tuple[str, int]:
        return entry.path, entry.entry_id

    def complete(self, request_id: str, result: object) -> None:
        if isinstance(result, ArchiveSessionHandle):
            self._sessions[result.session_id] = result
            self.current_session = result
        kind = next(call[1] for call in self.calls if call[0] == request_id)
        self.result_ready.emit(request_id, kind, result)

    def fail(self, request_id: str, error: object) -> None:
        self.request_failed.emit(request_id, error)

    def retry_failed(self, request_id: str) -> str:
        _identifier, kind, payload, generation = next(call for call in self.calls if call[0] == request_id)
        return self._request(kind, payload, generation)

    def batch(self, request_id: str, result: object) -> None:
        kind = next(call[1] for call in self.calls if call[0] == request_id)
        self.batch_ready.emit(request_id, kind, result)

    def latest(self, kind: str) -> tuple[str, object, int]:
        request_id, _kind, payload, generation = next(
            call for call in reversed(self.calls) if call[1] == kind
        )
        return request_id, payload, generation


def _open_flat(
    service: _FakeCatalogueService,
    controller: ArchiveRemoteCatalogueController,
    *,
    session: ArchiveSessionHandle | None = None,
    query_id: str = "query-a",
    rows: tuple[ArchiveEntryDto, ...] | None = None,
    total: int | None = None,
) -> tuple[ArchiveSessionHandle, ArchiveQueryHandle]:
    opened = session or _session()
    controller.open_archive("C:/game", query=ArchiveQuery("", view_mode=ArchiveViewMode.FLAT))
    open_id, _payload, generation = service.latest("open_archive")
    service.complete(open_id, opened)
    query_request_id, query, query_generation = service.latest("create_query")
    assert query.session_id == opened.session_id
    assert query_generation == generation
    page_rows = rows or (_entry(0, session=opened.session_id), _entry(1, session=opened.session_id))
    match_count = len(page_rows) if total is None else total
    handle = ArchiveQueryHandle(opened.session_id, query_id, generation, match_count)
    service.complete(query_request_id, handle)
    page_request_id, page_request, _ = service.latest("fetch_page")
    service.complete(
        page_request_id,
        ArchivePage(
            opened.session_id,
            handle.query_id,
            handle.generation,
            handle.total_matches,
            page_request.page_start,
            page_rows,
        ),
    )
    return opened, handle


def test_open_keeps_previous_rows_until_new_first_page_is_ready() -> None:
    _app()
    service = _FakeCatalogueService()
    model = RemoteArchiveBrowserModel(page_size=4)
    old_handle = ArchiveQueryHandle("old-session", "old-query", 1, 1)
    old_entry = _entry(90, session="old-session", path="old/visible.pac")
    model.publish_query(old_handle, view_mode=ArchiveViewMode.FLAT, prime=False)
    assert model.accept_page(ArchivePage("old-session", "old-query", 1, 1, 0, (old_entry,)))
    controller = ArchiveRemoteCatalogueController(service, model)
    published: list[ArchiveQueryHandle] = []
    controller.queryPublished.connect(published.append)

    controller.open_archive("C:/game", query=ArchiveQuery(""), ignored_folders=("Extras/Old",), use_default_ignored_folders=False)
    open_id, _request, generation = service.latest("open_archive")
    assert _request.ignored_folders == ("Extras/Old",)
    assert _request.use_default_ignored_folders is False
    assert model.data(model.index(0, 0)) == "visible.pac"
    service.complete(open_id, _session())
    query_request_id, _query, _ = service.latest("create_query")
    service.complete(query_request_id, ArchiveQueryHandle("session-a", "query-new", generation, 2))
    assert model.data(model.index(0, 0)) == "visible.pac"

    page_request_id, page_request, _ = service.latest("fetch_page")
    rows = (_entry(0), _entry(1))
    service.complete(
        page_request_id,
        ArchivePage("session-a", "query-new", generation, 2, page_request.page_start, rows),
    )

    assert model.data(model.index(0, 0)) == "file_0.pac"
    assert controller.current_session == _session()
    assert published[-1].query_id == "query-new"


def test_extension_counts_dispatch_before_publication_warmups_without_blocking_rows() -> None:
    _app()
    service = _FakeCatalogueService()
    model = RemoteArchiveBrowserModel(page_size=4)
    controller = ArchiveRemoteCatalogueController(service, model)
    order = []
    original_facets = service.facets

    def facets(session_id, **options):
        order.append("facets")
        return original_facets(session_id, **options)

    service.facets = facets

    def warmup():
        order.append("warmup")
        assert model.data(model.index(0, 0)) == "file_0.pac"

    controller.queryPublished.connect(lambda _handle: QTimer.singleShot(0, warmup))
    _open_flat(service, controller)
    assert model.data(model.index(0, 0)) == "file_0.pac"
    assert order == []
    _drain_events()
    assert order == ["facets", "warmup"]
    request_id, _session_id, _generation = service.latest("facets")
    assert request_id in controller._requests  # Counts can remain pending while rows are usable.
    controller.cancel_pending()


def test_queued_extension_counts_do_not_run_after_a_new_root_request() -> None:
    _app()
    service = _FakeCatalogueService()
    model = RemoteArchiveBrowserModel(page_size=4)
    controller = ArchiveRemoteCatalogueController(service, model)
    _open_flat(service, controller)
    controller.open_archive("C:/different-game", query=ArchiveQuery("", view_mode=ArchiveViewMode.FLAT))
    _drain_events()
    assert not any(kind == "facets" for _identifier, kind, _payload, _generation in service.calls)
    assert model.data(model.index(0, 0)) == "file_0.pac"
    controller.cancel_pending()


def test_filter_generations_cancel_obsolete_query_and_ignore_late_result() -> None:
    _app()
    service = _FakeCatalogueService()
    model = RemoteArchiveBrowserModel(page_size=4)
    controller = ArchiveRemoteCatalogueController(service, model)
    _open_flat(service, controller)

    first_generation = controller.apply_query(ArchiveQuery("", include_text="first"))
    first_id, _first_query, _ = service.latest("create_query")
    second_generation = controller.apply_query(ArchiveQuery("", include_text="second"))
    second_id, second_query, _ = service.latest("create_query")

    assert second_generation == first_generation + 1
    assert first_id in service.cancelled
    service.complete(first_id, ArchiveQueryHandle("session-a", "stale", first_generation, 50))
    assert model.query_handle is not None and model.query_handle.query_id == "query-a"
    assert second_query.include_text == "second"

    service.complete(second_id, ArchiveQueryHandle("session-a", "current", second_generation, 1))
    page_id, page_request, _ = service.latest("fetch_page")
    service.complete(
        page_id,
        ArchivePage("session-a", "current", second_generation, 1, page_request.page_start, (_entry(7),)),
    )
    assert model.query_handle is not None and model.query_handle.query_id == "current"
    assert model.data(model.index(0, 0)) == "file_7.pac"


def test_missing_page_signal_dispatches_bounded_service_fetch_and_accepts_result() -> None:
    _app()
    service = _FakeCatalogueService()
    model = RemoteArchiveBrowserModel(page_size=4)
    controller = ArchiveRemoteCatalogueController(service, model)
    _open_flat(service, controller, rows=tuple(_entry(index) for index in range(4)), total=8)
    handle = model.query_handle
    assert handle is not None

    assert model.data(model.index(6, 0)) == "Loading..."
    _drain_events()
    request_id, request, generation = service.latest("fetch_page")
    assert request.page_start == 4
    assert request.page_size == 4
    service.complete(
        request_id,
        ArchivePage("session-a", handle.query_id, handle.generation, 8, 4, tuple(_entry(index) for index in range(4, 8))),
    )
    assert generation == controller.generation
    assert model.data(model.index(6, 0)) == "file_6.pac"


def test_selection_restore_resolves_query_row_then_waits_for_its_page() -> None:
    _app()
    service = _FakeCatalogueService()
    model = RemoteArchiveBrowserModel(page_size=256)
    controller = ArchiveRemoteCatalogueController(service, model)
    _open_flat(service, controller, rows=tuple(_entry(index) for index in range(2)))
    selected = _entry(700)
    ready_rows: list[int] = []
    controller.selectionIndexReady.connect(lambda index: ready_rows.append(index.row()))

    generation = controller.apply_query(
        ArchiveQuery("", include_text="model"),
        selection_identity=selected.identity,
    )
    query_id, _query, _ = service.latest("create_query")
    service.complete(query_id, ArchiveQueryHandle("session-a", "query-selection", generation, 1_000))
    page_id, page_request, _ = service.latest("fetch_page")
    service.complete(
        page_id,
        ArchivePage(
            "session-a",
            "query-selection",
            generation,
            1_000,
            page_request.page_start,
            tuple(_entry(index) for index in range(256)),
        ),
    )
    lookup_id, lookup, _ = service.latest("resolve_entries")
    assert lookup.query_id == "query-selection"
    service.batch(lookup_id, ArchiveLookupResult("session-a", (selected,), 1, False, (700,)))
    service.complete(lookup_id, ArchiveLookupResult("session-a", (), 1, False, ()))
    assert ready_rows == []
    _drain_events()
    selected_page_id, _kind, selected_page_request, _generation = next(
        call
        for call in reversed(service.calls)
        if call[1] == "fetch_page" and call[2].page_start == 512
    )
    assert selected_page_request.page_start == 512
    rows = tuple(selected if index == 700 else _entry(index) for index in range(512, 768))
    service.complete(
        selected_page_id,
        ArchivePage("session-a", "query-selection", generation, 1_000, 512, rows),
    )
    assert ready_rows == [700]


def test_changed_fingerprint_disables_actions_until_replacement_session_publishes() -> None:
    _app()
    service = _FakeCatalogueService()
    model = RemoteArchiveBrowserModel(page_size=4)
    controller = ArchiveRemoteCatalogueController(service, model)
    _open_flat(service, controller, session=_session(fingerprint="fingerprint-old"))
    safety: list[bool] = []
    controller.actionsSafeChanged.connect(safety.append)

    controller.open_archive("C:/game", force_refresh=True)
    open_id, _request, generation = service.latest("open_archive")
    service.complete(open_id, _session("session-new", "fingerprint-new"))
    assert safety == [False]
    query_id, _query, _ = service.latest("create_query")
    service.complete(query_id, ArchiveQueryHandle("session-new", "query-new", generation, 1))
    page_id, page_request, _ = service.latest("fetch_page")
    service.complete(
        page_id,
        ArchivePage("session-new", "query-new", generation, 1, page_request.page_start, (_entry(1, session="session-new"),)),
    )
    assert safety == [False, True]
    assert controller.actions_safe


def test_folder_and_category_queries_publish_worker_children_and_facets() -> None:
    _app()
    service = _FakeCatalogueService()
    model = RemoteArchiveBrowserModel(child_page_size=32)
    controller = ArchiveRemoteCatalogueController(service, model)

    controller.open_archive("C:/game", query=ArchiveQuery("", view_mode=ArchiveViewMode.FOLDERS))
    open_id, _request, generation = service.latest("open_archive")
    service.complete(open_id, _session())
    query_id, _query, _ = service.latest("create_query")
    service.complete(query_id, ArchiveQueryHandle("session-a", "folders", generation, 10))
    children_id, children_request, _ = service.latest("fetch_children")
    assert children_request.offset == 0
    service.complete(
        children_id,
        ArchiveChildrenResult(
            "session-a",
            "folders",
            (ArchiveChildNode("character", "character", True, 10),),
            False,
            total_children=1,
        ),
    )
    assert model.rowCount() == 1
    assert model.data(model.index(0, 0)) == "character (10)"

    controller.apply_query(ArchiveQuery("", view_mode=ArchiveViewMode.CATEGORIES))
    category_query_id, _query, category_generation = service.latest("create_query")
    service.complete(category_query_id, ArchiveQueryHandle("session-a", "categories", category_generation, 10))
    facets_id, scope, _ = service.latest("facets")
    # The categories count the files this query matched, not the whole game.
    assert scope == ("session-a", "categories")
    service.complete(
        facets_id,
        ArchiveFacetsResult("session-a", (), (), (), (ArchiveFacet("TextureImage", "TextureImage", 10),)),
    )
    assert model.rowCount() == 1
    assert model.data(model.index(0, 0)) == "Texture / Image (10)"


def test_structure_picker_uses_session_scoped_package_root_children() -> None:
    _app()
    service = _FakeCatalogueService()
    model = RemoteArchiveBrowserModel(page_size=4)
    controller = ArchiveRemoteCatalogueController(service, model)
    _open_flat(service, controller)
    ready: list[tuple[str, ArchiveChildrenResult]] = []
    controller.structureChildrenReady.connect(lambda parent, result: ready.append((parent, result)))

    controller.request_structure_children("")
    children_id, payload, request_generation = service.latest("fetch_structure_children")
    session_id, request = payload
    assert session_id == "session-a"
    assert request.query_id == ""
    assert request.parent_path is None
    assert request.include_package_root
    assert request_generation == controller.generation
    result = ArchiveChildrenResult(
        "session-a",
        "",
        (ArchiveChildNode("0009", "0009", True, 2_000),),
        False,
        total_children=1,
    )
    service.complete(children_id, result)

    assert ready == [("", result)]


def test_invalid_first_page_fails_closed_without_replacing_previous_view() -> None:
    _app()
    service = _FakeCatalogueService()
    model = RemoteArchiveBrowserModel(page_size=4)
    controller = ArchiveRemoteCatalogueController(service, model)
    _open_flat(service, controller, query_id="old-query")
    failures: list[str] = []
    controller.requestFailed.connect(lambda kind, _error: failures.append(kind))

    controller.apply_query(ArchiveQuery("", include_text="new"))
    query_id, _query, generation = service.latest("create_query")
    service.complete(query_id, ArchiveQueryHandle("session-a", "new-query", generation, 5))
    page_id, _page, _ = service.latest("fetch_page")
    service.complete(
        page_id,
        ArchivePage("session-a", "new-query", generation, 5, 4, (_entry(4),)),
    )

    assert failures == ["publish"]
    assert model.query_handle is not None and model.query_handle.query_id == "old-query"
    assert model.data(model.index(0, 0)) == "file_0.pac"


def test_recovered_page_adopts_query_and_preserves_previous_rows() -> None:
    _app()
    service = _FakeCatalogueService()
    model = RemoteArchiveBrowserModel(page_size=4)
    controller = ArchiveRemoteCatalogueController(service, model)
    _open_flat(
        service,
        controller,
        session=_session("session-old", "same-fingerprint"),
        rows=tuple(_entry(index, session="session-old") for index in range(4)),
        total=8,
    )

    assert model.data(model.index(6, 0)) == "Loading..."
    _drain_events()
    page_id, page_request, _ = service.latest("fetch_page")
    query_requests = sum(call[1] == "create_query" for call in service.calls)
    recovered = _session("session-recovered", "same-fingerprint")
    service._sessions[recovered.session_id] = recovered
    service.current_session = recovered
    service.complete(
        page_id,
        ArchivePage(
            recovered.session_id,
            "query-recovered-internally",
            controller.generation,
            8,
            page_request.page_start,
            tuple(_entry(index, session=recovered.session_id) for index in range(4, 8)),
        ),
    )

    assert controller.current_session == recovered
    assert model.query_handle is not None and model.query_handle.query_id == "query-recovered-internally"
    assert sum(call[1] == "create_query" for call in service.calls) == query_requests
    assert model.data(model.index(0, 0)) == "file_0.pac"
    assert model.data(model.index(6, 0)) == "file_6.pac"
    assert model.entry_for_index(model.index(0, 0)).session_id == recovered.session_id


def test_page_failure_waits_for_targeted_manual_retry_instead_of_redraw_replay() -> None:
    _app()
    service = _FakeCatalogueService()
    model = RemoteArchiveBrowserModel(page_size=4)
    controller = ArchiveRemoteCatalogueController(service, model)
    _open_flat(service, controller, rows=tuple(_entry(index) for index in range(4)), total=8)
    model.data(model.index(6, 0))
    _drain_events()
    page_id, payload, _ = service.latest("fetch_page")
    service.fail(page_id, RuntimeError("terminal page error"))
    calls = len(service.calls)
    for _ in range(5):
        model.data(model.index(6, 0))
        _drain_events()
    assert len(service.calls) == calls
    assert model.data(model.index(0, 0)) == "file_0.pac"
    assert controller.retry_failed_operation()
    retry_id, retry_payload, generation = service.latest("fetch_page")
    assert retry_payload == payload and retry_id != page_id
    handle = model.query_handle
    service.complete(retry_id, ArchivePage(handle.session_id, handle.query_id, generation, 8, 4,
        tuple(_entry(index) for index in range(4, 8))))
    assert model.data(model.index(6, 0)) == "file_6.pac"


def test_cancelled_refresh_preserves_uncached_paging_in_the_previous_view() -> None:
    _app()
    service = _FakeCatalogueService()
    model = RemoteArchiveBrowserModel(page_size=4)
    controller = ArchiveRemoteCatalogueController(service, model)
    _open_flat(service, controller, rows=tuple(_entry(index) for index in range(4)), total=8)
    controller.open_archive("C:/different-root", force_refresh=True)
    controller.cancel_pending()
    assert model.data(model.index(0, 0)) == "file_0.pac"
    model.data(model.index(6, 0))
    _drain_events()
    page_id, request, generation = service.latest("fetch_page")
    assert request.query_id == "query-a"
    service.complete(page_id, ArchivePage("session-a", request.query_id, generation, 8, 4,
        tuple(_entry(index) for index in range(4, 8))))
    assert model.data(model.index(6, 0)) == "file_6.pac"


def test_manual_structure_retry_leaves_uncached_archive_paging_available() -> None:
    _app()
    service = _FakeCatalogueService()
    model = RemoteArchiveBrowserModel(page_size=4)
    controller = ArchiveRemoteCatalogueController(service, model)
    _open_flat(service, controller, rows=tuple(_entry(index) for index in range(4)), total=8)
    controller.request_structure_children("")
    children_id, payload, _ = service.latest("fetch_structure_children")
    service.fail(children_id, RuntimeError("terminal folder error"))
    assert controller.retry_failed_operation()
    retry_id, retry_payload, _ = service.latest("fetch_structure_children")
    assert retry_payload == payload
    calls = len(service.calls)
    controller.request_structure_children("")
    assert len(service.calls) == calls
    service.complete(retry_id, ArchiveChildrenResult("session-a", "", (), False, total_children=0))
    assert model.data(model.index(6, 0)) == "Loading..."
    _drain_events()
    _, page, _ = service.latest("fetch_page")
    assert page.page_start == 4 and page.query_id == "query-a"


def _named(entry: ArchiveEntryDto, name: str) -> ArchiveEntryDto:
    return replace(entry, known_name=name, exact_name=name)


def test_item_names_landing_after_rows_refetch_the_loaded_flat_pages() -> None:
    _app()
    service = _FakeCatalogueService()
    model = RemoteArchiveBrowserModel(page_size=16)
    controller = ArchiveRemoteCatalogueController(service, model)
    session, handle = _open_flat(service, controller)
    _drain_events()
    assert model.data(model.index(0, 1)) == "-"
    fetches_before = sum(1 for call in service.calls if call[1] == "fetch_page")

    assert controller.refresh_item_names("other-session") == "skipped"
    assert controller.refresh_item_names(session.session_id) == "pages"
    _drain_events()
    page_requests = [call for call in service.calls if call[1] == "fetch_page"]
    assert len(page_requests) == fetches_before + 1
    page_id, page_request, _ = service.latest("fetch_page")
    assert page_request.page_start == 0
    # The old copy stays on screen until the refetched page lands.
    assert model.data(model.index(0, 0)) == "file_0.pac"
    named_rows = (
        _named(_entry(0), "Iron Sword"),
        _named(_entry(1), "Oak Shield"),
    )
    service.complete(
        page_id,
        ArchivePage(session.session_id, handle.query_id, handle.generation, handle.total_matches, 0, named_rows),
    )
    assert model.data(model.index(0, 1)) == "Iron Sword"
    assert model.data(model.index(1, 1)) == "Oak Shield"


def test_item_names_rerun_a_text_query_that_was_evaluated_without_names() -> None:
    _app()
    service = _FakeCatalogueService()
    model = RemoteArchiveBrowserModel(page_size=16)
    controller = ArchiveRemoteCatalogueController(service, model)
    session, _handle = _open_flat(service, controller)
    text_query = ArchiveQuery(session.session_id, include_text="sword", view_mode=ArchiveViewMode.FLAT)
    controller.apply_query(text_query)
    query_id, _query, generation = service.latest("create_query")
    service.complete(query_id, ArchiveQueryHandle(session.session_id, "query-text", generation, 1))
    page_id, _page, _ = service.latest("fetch_page")
    service.complete(page_id, ArchivePage(session.session_id, "query-text", generation, 1, 0, (_entry(0),)))
    queries_before = sum(1 for call in service.calls if call[1] == "create_query")

    assert controller.refresh_item_names(session.session_id) == "requery"
    queries = [call for call in service.calls if call[1] == "create_query"]
    assert len(queries) == queries_before + 1
    assert queries[-1][2].include_text == "sword"


def test_item_names_landing_while_a_query_is_staged_are_applied_after_it_publishes() -> None:
    _app()
    service = _FakeCatalogueService()
    model = RemoteArchiveBrowserModel(page_size=16)
    controller = ArchiveRemoteCatalogueController(service, model)
    session, _handle = _open_flat(service, controller)
    controller.apply_query(ArchiveQuery(session.session_id, view_mode=ArchiveViewMode.FLAT))
    assert controller.refresh_item_names(session.session_id) == "deferred"
    query_id, _query, generation = service.latest("create_query")
    service.complete(query_id, ArchiveQueryHandle(session.session_id, "query-b", generation, 2))
    page_id, _page, _ = service.latest("fetch_page")
    service.complete(page_id, ArchivePage(session.session_id, "query-b", generation, 2, 0, (_entry(0), _entry(1))))
    fetches_after_publish = sum(1 for call in service.calls if call[1] == "fetch_page")
    _drain_events()
    assert sum(1 for call in service.calls if call[1] == "fetch_page") > fetches_after_publish


def test_item_names_refresh_folder_rows_in_place_without_collapsing_the_tree() -> None:
    _app()
    service = _FakeCatalogueService()
    model = RemoteArchiveBrowserModel(child_page_size=32)
    controller = ArchiveRemoteCatalogueController(service, model)
    controller.open_archive("C:/game", query=ArchiveQuery("", view_mode=ArchiveViewMode.FOLDERS))
    open_id, _request, generation = service.latest("open_archive")
    service.complete(open_id, _session())
    query_id, _query, _ = service.latest("create_query")
    service.complete(query_id, ArchiveQueryHandle("session-a", "folders", generation, 2))
    children_id, _children_request, _ = service.latest("fetch_children")
    files = (_entry(4, path="model/sword.pac"), _entry(5, path="model/shield.pac"))
    service.complete(
        children_id,
        ArchiveChildrenResult(
            "session-a",
            "folders",
            tuple(ArchiveChildNode(entry.path, entry.path.rsplit("/", 1)[-1], False, 1, entry) for entry in files),
            False,
            total_children=2,
        ),
    )
    assert model.rowCount() == 2
    assert model.data(model.index(0, 1)) == "-"

    assert controller.refresh_item_names("session-a") == "tree"
    lookup_id, lookup, _ = service.latest("resolve_entries")
    assert tuple(sorted(lookup.entry_ids)) == (4, 5)
    service.batch(lookup_id, ArchiveLookupResult("session-a", (_named(files[0], "Iron Sword"),), 2, False))
    service.complete(lookup_id, ArchiveLookupResult("session-a", (_named(files[1], "Oak Shield"),), 2, False))
    assert model.rowCount() == 2
    assert model.data(model.index(0, 1)) == "Iron Sword"
    assert model.data(model.index(1, 1)) == "Oak Shield"

    # A failed refresh is quiet: only the Item Name column was being updated.
    failures: list[str] = []
    controller.requestFailed.connect(lambda kind, _error: failures.append(kind))
    assert controller.refresh_item_names("session-a") == "tree"
    retry_id, _lookup, _ = service.latest("resolve_entries")
    service.fail(retry_id, RuntimeError("worker restarted"))
    assert failures == []
    assert model.data(model.index(0, 1)) == "Iron Sword"


def test_item_names_landing_during_an_open_are_applied_once_it_publishes() -> None:
    _app()
    service = _FakeCatalogueService()
    model = RemoteArchiveBrowserModel(page_size=16)
    controller = ArchiveRemoteCatalogueController(service, model)
    controller.open_archive("C:/game", query=ArchiveQuery("", view_mode=ArchiveViewMode.FLAT))
    open_id, _payload, generation = service.latest("open_archive")
    opened = _session()
    service.complete(open_id, opened)
    # A cached name index can land before the first page of a fresh open.
    assert controller.current_session is None
    assert controller.refresh_item_names(opened.session_id, allow_requery=False) == "deferred"
    query_id, _query, _ = service.latest("create_query")
    handle = ArchiveQueryHandle(opened.session_id, "query-open", generation, 2)
    service.complete(query_id, handle)
    page_id, _page, _ = service.latest("fetch_page")
    service.complete(page_id, ArchivePage(opened.session_id, "query-open", generation, 2, 0, (_entry(0), _entry(1))))
    fetches_after_publish = sum(1 for call in service.calls if call[1] == "fetch_page")
    _drain_events()
    assert sum(1 for call in service.calls if call[1] == "fetch_page") > fetches_after_publish


def test_item_names_do_not_rerun_a_text_query_when_the_caller_forbids_it() -> None:
    _app()
    service = _FakeCatalogueService()
    model = RemoteArchiveBrowserModel(page_size=16)
    controller = ArchiveRemoteCatalogueController(service, model)
    session, _handle = _open_flat(service, controller)
    controller.apply_query(ArchiveQuery(session.session_id, include_text="sword", view_mode=ArchiveViewMode.FLAT))
    query_id, _query, generation = service.latest("create_query")
    service.complete(query_id, ArchiveQueryHandle(session.session_id, "query-text", generation, 1))
    page_id, _page, _ = service.latest("fetch_page")
    service.complete(page_id, ArchivePage(session.session_id, "query-text", generation, 1, 0, (_entry(0),)))
    queries_before = sum(1 for call in service.calls if call[1] == "create_query")
    assert controller.refresh_item_names(session.session_id, allow_requery=False) == "pages"
    assert sum(1 for call in service.calls if call[1] == "create_query") == queries_before
