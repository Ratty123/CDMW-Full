"""The game's own item icons, read from the archive worker for Item Icons.

The archive list lives in the archive worker, not in this process, so the tool
asks for the icon rows by name and pages through the answer.
"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from cdmw.domain.archives.catalogue import (
    ArchivePage,
    ArchiveQuery,
    ArchiveQueryHandle,
    ArchiveSessionHandle,
)
from cdmw.domain.archives.catalogue_operations import ARCHIVE_BACKEND_MAXIMUM_PAGE_SIZE, FetchPageRequest
from cdmw.ui.item_icons.state import is_probable_item_icon_entry


class ItemIconTargetCatalogue(QObject):
    """Loads the icon DDS entries of one archive session, once per session."""

    entries_changed = Signal()
    failed = Signal(str)

    def __init__(self, service: object, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._service = service
        self._session: ArchiveSessionHandle | None = None
        self._request_id = ""
        self._query_id = ""
        self._generation = 0
        self._received = 0
        self._collected: list[object] = []
        self.entries: list[object] = []
        self.loading = False
        service.result_ready.connect(self._handle_result)
        service.request_failed.connect(self._handle_failure)
        service.request_cancelled.connect(self._handle_cancelled)

    def set_session(self, session: ArchiveSessionHandle | None) -> None:
        if session is not None and self._session is not None and session.session_id == self._session.session_id:
            return
        self.cancel()
        self._session = session
        self.entries = []
        if session is None:
            self.entries_changed.emit()
            return
        self._generation += 1
        self._collected = []
        self._received = 0
        self.loading = True
        self._submit(
            lambda: self._service.create_query(
                ArchiveQuery(session_id=session.session_id, include_text="icon", extensions=(".dds",)),
                ui_generation=self._generation,
            )
        )
        self.entries_changed.emit()

    def cancel(self) -> None:
        request_id, self._request_id = self._request_id, ""
        self.loading = False
        if request_id:
            self._service.cancel(request_id)

    def _submit(self, send: object) -> None:
        try:
            self._request_id = str(send())
        except Exception as exc:
            self._stop_with(str(exc))

    def _stop_with(self, message: str) -> None:
        self._request_id = ""
        self.loading = False
        # The next visit asks again.
        self._session = None
        self.failed.emit(message or "The game's icons could not be listed.")

    def _handle_result(self, request_id: str, _operation: str, payload: object) -> None:
        if not self._request_id or request_id != self._request_id:
            return
        self._request_id = ""
        if isinstance(payload, ArchiveQueryHandle):
            self._query_id = payload.query_id
            if payload.total_matches:
                self._fetch(0)
            else:
                self._finish()
            return
        if not isinstance(payload, ArchivePage):
            self._stop_with("The archive worker returned an unexpected icon list.")
            return
        self._received += len(payload.rows)
        self._collected.extend(row for row in payload.rows if is_probable_item_icon_entry(row))
        if payload.rows and self._received < payload.total_matches:
            self._fetch(self._received)
        else:
            self._finish()

    def _fetch(self, start: int) -> None:
        self._submit(
            lambda: self._service.fetch_page(
                FetchPageRequest(self._query_id, start, ARCHIVE_BACKEND_MAXIMUM_PAGE_SIZE),
                ui_generation=self._generation,
            )
        )

    def _finish(self) -> None:
        self.loading = False
        self.entries = [self._service.compatibility_entry(row) for row in self._collected]
        self._collected = []
        self.entries_changed.emit()

    def _handle_failure(self, request_id: str, error: object) -> None:
        if self._request_id and request_id == self._request_id:
            self._stop_with(str(getattr(error, "message", "") or error or ""))

    def _handle_cancelled(self, request_id: str) -> None:
        if self._request_id and request_id == self._request_id:
            self._request_id = ""
            self.loading = False
            self._session = None


__all__ = ["ItemIconTargetCatalogue"]
