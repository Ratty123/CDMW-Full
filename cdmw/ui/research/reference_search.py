"""Find the game files that name a Research target among all loaded archives."""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from cdmw.domain.research.contracts import RESEARCH_REFERENCE_SOURCE_EXTENSIONS
from cdmw.models import ArchiveEntry


def reference_target_path(text: str) -> str:
    """A typed target as an archive path; a leading package folder (``0009/``) is not part of it."""

    parts = [part for part in str(text or "").strip().replace("\\", "/").split("/") if part]
    if len(parts) > 1 and len(parts[0]) == 4 and parts[0].isdigit():
        parts = parts[1:]
    return "/".join(parts)


def target_lists_its_textures(path: str) -> bool:
    """Whether the target is a text file that names textures, rather than something others name."""

    return PurePosixPath(path.lower()).suffix in RESEARCH_REFERENCE_SOURCE_EXTENSIONS


class ResearchReferenceSearchMixin:
    """Runs the same "who uses this" search as Browse Archives for the References page."""

    _reference_search = None
    _reference_search_target = ""
    _reference_search_pending = False

    @property
    def references_busy(self) -> bool:
        return self.resolve_thread is not None or self._reference_search_pending

    def _start_reference_search(self, target_path: str) -> None:
        from cdmw.services.archive_reference_search import ArchiveReferenceSearchController

        if self._reference_search is None:
            self._reference_search = ArchiveReferenceSearchController(self.archive_catalogue_service, self)
            self._reference_search.updated.connect(self._handle_reference_search_update)
        # Only the path is compared, so a target that is no longer in the game can be searched for too.
        target = ArchiveEntry(
            path=target_path, pamt_path=Path(), paz_file=Path(), offset=0, comp_size=0, orig_size=0, flags=0, paz_index=0
        )
        self._reference_search_target = target_path
        self._reference_search_pending = True
        started = self._reference_search.start(target, session_id=self.archive_catalogue_session.session_id)
        if not started:
            self._reference_search_pending = False
            self._handle_reference_error("The previous reference search is still stopping. Try again in a moment.")
            self.reference_resolve_button.setEnabled(True)

    def _handle_reference_search_update(self, state: object) -> None:
        if not self._reference_search_pending:
            return
        name = PurePosixPath(self._reference_search_target).name
        if not state.finished:
            total = max(int(state.total), int(state.scanned))
            detail = f"Searching the game files for {name}: {state.scanned:,} read, {len(state.references):,} found"
            self._handle_reference_progress(int(state.scanned), total, detail)
            return
        self._reference_search_pending = False
        if state.cancelled or state.error:
            self._handle_reference_error(state.error or "The reference search was stopped.")
            self.reference_resolve_button.setEnabled(True)
            return
        self._start_reference_worker(
            self._reference_search_target,
            source_paths=[reference.resolved_archive_path for reference in state.references],
            searched_count=int(state.scanned),
        )

    def _cancel_reference_search(self) -> None:
        self._reference_search_pending = False
        if self._reference_search is not None:
            self._reference_search.cancel()

    def _reference_search_workers(self) -> tuple:
        return () if self._reference_search is None else tuple(self._reference_search.iter_shutdown_workers())


__all__ = ["ResearchReferenceSearchMixin", "reference_target_path", "target_lists_its_textures"]
