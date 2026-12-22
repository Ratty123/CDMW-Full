"""One body or face with its related files, looked up by its exact archive path.

The character catalogue knows these files too, but it answers its first question only after
listing every character in the game, which takes many seconds. The path is known here, so
this asks the archive worker for that one file and prepares it as Browse Archives does.
"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from cdmw.domain.archives.catalogue import ArchiveLookupKind
from cdmw.services.archive_catalogue_service import served_ui_generation
from cdmw.ui.archive_browser.remote_entry_lookup import (
    ArchiveRemoteEntryLookup,
    lookup_requests,
    normalized_lookup_path,
)
from cdmw.ui.archive_browser.remote_preview_dependencies import ArchiveRemotePreviewDependencyProvider
from cdmw.ui.archive_browser.workflow_dependencies import ArchiveWorkflowDependencyContext

FINDING, READING = "finding_files", "preparing_files"
_TOKEN = 1


class TattooBodyLookup(QObject):
    """From an archive path to the entry and files the Mesh Editor opens."""

    #: entry, dependencies, error ("" when found); sent once.
    done = Signal(object, object, str)
    #: ``FINDING`` or ``READING``, files done, files in all (0 while not known).
    progress = Signal(str, int, int)

    def __init__(self, service: object, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._service = service
        self._path = ""
        self._finished = False
        self._lookup: ArchiveRemoteEntryLookup | None = None
        self._files = ArchiveRemotePreviewDependencyProvider(service, self, include_content_analysis=False)
        self._files.ready.connect(self._prepared)
        self._files.failed.connect(lambda _token, message: self._finish(error=str(message)))
        self._files.progress.connect(lambda _token, stage, completed, total: self.progress.emit(stage, completed, total))

    def start(self, path: str) -> None:
        self._path = normalized_lookup_path(path)
        session = getattr(self._service, "current_session", None)
        if session is None:
            self._finish(error="Load the game archives first.")
            return
        self._lookup = ArchiveRemoteEntryLookup(
            self._service, session.session_id,
            lookup_requests(session.session_id, ArchiveLookupKind.EXACT_PATHS, (self._path,)),
            on_done=self._found, on_error=lambda message: self._finish(error=message),
            ui_generation=served_ui_generation(self._service), parent=self)
        self.progress.emit(FINDING, 0, 0)
        self._lookup.start()

    def cancel(self) -> None:
        self._finished = True
        if self._lookup is not None:
            self._lookup.cancel()
        self._files.cancel(clear_snapshot=True)

    def _found(self, outcome) -> None:
        copies = [entry for entry in outcome.entries if normalized_lookup_path(entry.path) == self._path]
        if not copies:
            self._finish(error=f"The loaded archives have no file {self._path}.")
            return
        # The copy the game reads: an override wins, as Browse Archives lists it.
        self._files.request(next((copy for copy in copies if copy.is_active_override), copies[0]), ui_request_id=_TOKEN)

    def _prepared(self, _token: int, files) -> None:
        if files.truncated or any(entry.prepared_path is None for entry in files.entries):
            self._finish(error=f"{self._path} has incomplete or ambiguous dependencies.")
            return
        self._finish(files.selected_entry, ArchiveWorkflowDependencyContext(
            files.selected_entry, files.entries, files.entries_by_normalized_path, files.entries_by_basename, True))

    def _finish(self, entry=None, dependencies=None, error: str = "") -> None:
        if not self._finished:
            self._finished = True
            self.done.emit(entry, dependencies, error)


__all__ = ["FINDING", "READING", "TattooBodyLookup"]
