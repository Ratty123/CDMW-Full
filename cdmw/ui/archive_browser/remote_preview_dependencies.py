"""Latest-wins bounded dependency lookups for v2 previews and workflows."""

from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from pathlib import Path
from stat import S_ISREG
from typing import Mapping

from PySide6.QtCore import QObject, Signal

from cdmw.domain.archives.catalogue import (
    ArchiveAssociationPurpose,
    ArchiveAssociationRequest,
    ArchiveAssociationResult,
    ArchiveEntryDto,
    ArchiveLookupKind,
    ArchiveLookupRequest,
    ArchiveLookupResult,
)
from cdmw.domain.archives.catalogue_operations import (
    PrepareEntryResult,
    PrepareEntriesRequest,
    PrepareEntriesResult,
    UnreadableEntry,
)
from cdmw.domain.archives.constants import ARCHIVE_MESH_EXTENSIONS
from cdmw.models import ArchiveEntry, ArchiveEntryIdentity
from cdmw.services.archive_catalogue_service import ArchiveCatalogueService, served_ui_generation


MAX_ARCHIVE_PREVIEW_ENTRIES = 4096
MAX_ARCHIVE_PREVIEW_DEPENDENCIES = MAX_ARCHIVE_PREVIEW_ENTRIES - 1
MAX_ARCHIVE_PREVIEW_SNAPSHOTS = 4
# A model is drawn from its dependencies, so an incomplete set is refused. Every
# other file is drawn from its own bytes: for it an incomplete or failed lookup
# only shortens the related-files list, and a short list is kept as it is.
MAX_BEST_EFFORT_PREVIEW_DEPENDENCIES = 256


@dataclass(frozen=True, slots=True)
class ArchivePreviewDependencySet:
    """One selected row plus the bounded candidates supplied by the worker."""

    session_id: str
    entry_id: int
    entries: tuple[ArchiveEntry, ...]
    entries_by_normalized_path: Mapping[str, tuple[ArchiveEntry, ...]]
    entries_by_basename: Mapping[str, tuple[ArchiveEntry, ...]]
    total_candidates: int
    truncated: bool
    # True while the worker's name index was still building. The candidates are
    # complete; asking again once the build lands picks up their display names.
    secondary_index_pending: bool = False
    #: Related files the archives list but whose bytes cannot be read, such as a damaged mod texture.
    unreadable: tuple[UnreadableEntry, ...] = ()

    @property
    def selected_entry(self) -> ArchiveEntry:
        if not self.entries:
            raise ValueError("Archive preview dependency set has no selected entry.")
        return self.entries[0]

    @classmethod
    def from_dtos(
        cls,
        selected: ArchiveEntryDto,
        candidates: tuple[ArchiveEntryDto, ...],
        *,
        total_candidates: int,
        truncated: bool,
        prepared: Mapping[int, PrepareEntryResult],
        secondary_index_pending: bool = False,
    ) -> "ArchivePreviewDependencySet":
        ordered_dtos = (selected, *candidates)
        seen_ids: set[int] = set()
        entries: list[ArchiveEntry] = []
        paths: dict[str, list[ArchiveEntry]] = {}
        basenames: dict[str, list[ArchiveEntry]] = {}
        for dto in ordered_dtos:
            if dto.entry_id in seen_ids:
                continue
            seen_ids.add(dto.entry_id)
            entry = ArchiveCatalogueService.compatibility_entry(dto)
            prepared_item = prepared.get(dto.entry_id)
            if prepared_item is None:
                raise ValueError(f"Prepared preview source is missing for entry id {dto.entry_id}.")
            entry.prepared_path = Path(prepared_item.prepared_path)
            entry.prepared_size = prepared_item.size
            entry.prepared_sha256 = prepared_item.sha256
            entry.prepared_note = str(prepared_item.note or "")
            entry.content_analysis_json_path = (
                Path(prepared_item.content_analysis_json_path)
                if prepared_item.content_analysis_json_path
                else None
            )
            entry.content_analysis_text_path = (
                Path(prepared_item.content_analysis_text_path)
                if prepared_item.content_analysis_text_path
                else None
            )
            entry.content_analysis_version = str(prepared_item.content_analysis_version or "")
            entries.append(entry)
            normalized_path = _normalized(entry.path)
            if normalized_path:
                paths.setdefault(normalized_path, []).append(entry)
            basename = entry.basename.strip().casefold()
            if basename:
                basenames.setdefault(basename, []).append(entry)
        return cls(
            session_id=selected.session_id,
            entry_id=selected.entry_id,
            entries=tuple(entries),
            entries_by_normalized_path={key: tuple(value) for key, value in paths.items()},
            entries_by_basename={key: tuple(value) for key, value in basenames.items()},
            total_candidates=max(0, int(total_candidates)),
            truncated=bool(truncated),
            secondary_index_pending=bool(secondary_index_pending),
        )


    def with_added_entries(self, added: tuple[ArchiveEntry, ...]) -> "ArchivePreviewDependencySet":
        """This set plus files found elsewhere, such as files a DMM mod adds (experimental)."""
        if not added:
            return self
        paths = {key: list(value) for key, value in self.entries_by_normalized_path.items()}
        basenames = {key: list(value) for key, value in self.entries_by_basename.items()}
        for entry in added:
            paths.setdefault(_normalized(entry.path), []).append(entry)
            basenames.setdefault(entry.basename.strip().casefold(), []).append(entry)
        return replace(
            self,
            entries=(*self.entries, *added),
            entries_by_normalized_path={key: tuple(value) for key, value in paths.items()},
            entries_by_basename={key: tuple(value) for key, value in basenames.items()},
            total_candidates=self.total_candidates + len(added),
        )


@dataclass(slots=True)
class _PendingPreviewDependencies:
    request_id: str
    operation: str
    ui_request_id: int
    selected: ArchiveEntryDto
    overlay_token: tuple | None = None
    preferred_prefab_stems: tuple[str, ...] = ()
    scope_entry_ids: tuple[int, ...] = ()
    requested_component_entries: tuple[ArchiveEntryDto, ...] = ()
    component_entries: tuple[ArchiveEntryDto, ...] = ()
    enabled_prefab_component_paths: tuple[str, ...] = ()
    enabled_prefab_components_resolved: bool = False
    pending_enabled_prefab_matches: dict[str, ArchiveEntryDto] = field(default_factory=dict)
    association_index: int = 0
    candidates: dict[int, ArchiveEntryDto] = field(default_factory=dict)
    prepared: dict[int, PrepareEntryResult] = field(default_factory=dict)
    total_candidates: int = 0
    truncated: bool = False
    secondary_index_pending: bool = False
    unreadable: tuple[UnreadableEntry, ...] = ()


class _StampRelay(QObject):
    """Brings a stamp worker's result back to the UI thread."""

    done = Signal(int, object)


class _DmmAddedRelay(QObject):
    """Brings the files DMM adds, found on a worker, back to the UI thread."""

    done = Signal(object, object, object)


class ArchiveRemotePreviewDependencyProvider(QObject):
    """Resolve prepared dependency sets without retaining the global catalogue."""

    ready = Signal(int, object)
    failed = Signal(int, str)
    progress = Signal(int, str, int, int)

    def __init__(self, service: object, parent: QObject | None = None, *, include_content_analysis: bool = True,
                 dmm_overlay: bool = True, allow_unreadable_textures: bool = False) -> None:
        super().__init__(parent)
        self._service = service
        self._include_content_analysis = include_content_analysis
        #: False keeps the game's own files even when DMM serves others (experimental overlay).
        self._dmm_overlay = bool(dmm_overlay)
        #: True shows a model without the textures that cannot be read; its other files must be.
        self._allow_unreadable_textures = bool(allow_unreadable_textures)
        self._dmm_token: tuple[object, ...] | None = self._current_dmm_token()
        self._dmm_relay = _DmmAddedRelay(self)
        self._dmm_relay.done.connect(self._dmm_added_done)
        self._pending: _PendingPreviewDependencies | None = None
        self._snapshot: ArchivePreviewDependencySet | None = None
        self._snapshot_ui_request_id = -1
        self._snapshot_reuse_key: tuple[object, ...] | None = None
        self._snapshot_file_identities: dict[Path, tuple[int, ...]] | None = None
        self._queued_snapshot_request_id = -1
        # A set's dependencies can name thousands of files; their stamps are taken on a
        # worker thread (defect 2: 1.9 s on the UI thread for the Honor Guard set).
        # Every callback checks on arrival that its snapshot and request are still
        # current, so a newer snapshot, request or cancel leaves it without effect.
        self._stamp_job_id = 0
        self._stamp_jobs: dict[int, object] = {}
        # Requests that arrived while the current snapshot's stamps were being taken.
        self._recording_snapshot: ArchivePreviewDependencySet | None = None
        self._record_waiters: list[object] = []
        self._stamp_relay = _StampRelay(self)
        self._stamp_relay.done.connect(self._stamp_job_done)
        self._snapshots_by_identity: OrderedDict[
            ArchiveEntryIdentity,
            ArchivePreviewDependencySet,
        ] = OrderedDict()
        #: Held across arbitrary browsing by a workflow that armed an entry earlier and
        #: needs it again later -- an in-game swap target, whose source is chosen by
        #: browsing, which is exactly what evicts it from a four-slot LRU.
        self._pinned_identity: ArchiveEntryIdentity | None = None
        service.batch_ready.connect(self._handle_batch)
        service.result_ready.connect(self._handle_result)
        service.request_failed.connect(self._handle_failure)
        service.request_cancelled.connect(self._handle_cancelled)
        service.progress.connect(self._handle_progress)

    @property
    def pending_ui_request_id(self) -> int | None:
        if self._pending is not None:
            return self._pending.ui_request_id
        return self._queued_snapshot_request_id if self._queued_snapshot_request_id >= 0 else None

    def snapshot_for(self, ui_request_id: int, entry_id: int) -> ArchivePreviewDependencySet | None:
        snapshot = self._snapshot
        if snapshot is None:
            return None
        if snapshot.entry_id != int(entry_id) or self._snapshot_ui_request_id != int(ui_request_id):
            return None
        return snapshot

    def pin_entry(self, entry: ArchiveEntry | None) -> bool:
        """Exempt ``entry``'s snapshot from LRU eviction. Returns whether one is held.

        Pinning nothing (``None``) releases the previous pin.
        """

        if not isinstance(entry, ArchiveEntry):
            self._pinned_identity = None
            return False
        identity = entry.identity
        self._pinned_identity = identity
        if identity in self._snapshots_by_identity:
            self._snapshots_by_identity.move_to_end(identity)
            return True
        return False

    def _current_dmm_token(self) -> tuple[object, ...] | None:
        if not self._dmm_overlay:
            return None
        from cdmw.services.dmm_runtime_mount import current_overlay

        return current_overlay().state_token()

    def _dmm_state_changed(self) -> bool:
        """Whether DMM's overlay changed since the kept sets were prepared (toggle, mount, game update)."""

        token = self._current_dmm_token()
        if token == self._dmm_token:
            return False
        self._dmm_token = token
        # The kept sets' copies keep their stamps, so a reuse check would pass: no reuse.
        self._snapshot_reuse_key = None
        self._snapshots_by_identity.clear()
        return True

    def snapshot_for_entry(self, entry: ArchiveEntry) -> ArchivePreviewDependencySet | None:
        if not isinstance(entry, ArchiveEntry):
            return None
        self._dmm_state_changed()  # kept sets hold what DMM served then; they are prepared again
        identity = entry.identity
        snapshot_key = identity
        snapshot = self._snapshots_by_identity.get(identity)
        if snapshot is None:
            for candidate_key, candidate_snapshot in reversed(tuple(self._snapshots_by_identity.items())):
                if any(candidate.identity == identity for candidate in candidate_snapshot.entries):
                    snapshot_key = candidate_key
                    snapshot = candidate_snapshot
                    break
        if snapshot is not None:
            self._snapshots_by_identity.move_to_end(snapshot_key)
        return snapshot

    def request(
        self,
        selected: ArchiveEntryDto,
        *,
        ui_request_id: int,
        preferred_prefab_stems: tuple[str, ...] = (),
        scope_entry_ids: tuple[int, ...] = (),
        component_entries: tuple[ArchiveEntryDto, ...] = (),
        enabled_prefab_component_paths: tuple[str, ...] = (),
        reuse_prepared: bool = False,
    ) -> bool:
        normalized_prefab_stems = tuple(
            dict.fromkeys(
                str(stem or "").replace("\\", "/").rsplit("/", 1)[-1].casefold()
                for stem in preferred_prefab_stems
                if str(stem or "").strip()
            )
        )[:32]
        bounded_scope_entry_ids = tuple(
            dict.fromkeys(
                int(entry_id)
                for entry_id in scope_entry_ids
                if not isinstance(entry_id, bool) and int(entry_id) >= 0
            )
        )[:MAX_ARCHIVE_PREVIEW_ENTRIES]
        components = tuple({entry.entry_id: entry for entry in component_entries
                            if entry.entry_id != selected.entry_id}.values())
        if len(components) > 32 or any(entry.session_id != selected.session_id or entry.extension.casefold() != ".pac" for entry in component_entries):
            self.cancel(clear_snapshot=True)
            self.failed.emit(int(ui_request_id), "This choice has incomplete or ambiguous dependencies.")
            return False
        selected_path = _normalized(selected.path)
        normalized_enabled_component_paths = tuple(
            dict.fromkeys(
                path_key
                for raw in tuple(enabled_prefab_component_paths or ())
                if (path_key := _normalized(str(raw or ""))) and path_key != selected_path
            )
        )[:32]
        pending = self._pending
        if (
            reuse_prepared
            and pending is not None
            and pending.overlay_token == self._current_dmm_token()
            and pending.selected == selected
            and pending.preferred_prefab_stems == normalized_prefab_stems
            and pending.scope_entry_ids == bounded_scope_entry_ids
            and pending.requested_component_entries == components
            and pending.enabled_prefab_component_paths == normalized_enabled_component_paths
        ):
            # Open Mesh can ask for textures while this same row's dependency
            # lookup is still running. Retarget delivery instead of decoding
            # the same archive sources again after cancelling their first job.
            pending.ui_request_id = int(ui_request_id)
            return True
        self.cancel(clear_snapshot=False)
        if self._dmm_state_changed():
            self.cancel(clear_snapshot=True)
        reuse_key = (
            selected,
            normalized_prefab_stems,
            bounded_scope_entry_ids,
            components,
            normalized_enabled_component_paths,
        )
        snapshot = self._snapshot
        if (
            reuse_prepared
            and snapshot is not None
            and not snapshot.truncated
            and not snapshot.secondary_index_pending
            and self._snapshot_reuse_key == reuse_key
            and (self._snapshot_file_identities is not None or self._recording_snapshot is snapshot)
        ):
            self._snapshot_ui_request_id = int(ui_request_id)
            self._queued_snapshot_request_id = int(ui_request_id)
            # Keep cached delivery queued just like worker completion. The files are
            # compared off the UI thread; unchanged, the snapshot is published, changed,
            # the lookup starts as if nothing had been reused. A new selection or a
            # cancellation invalidates the check before it can publish.
            recorded = self._snapshot_file_identities

            def unchanged_or_lookup(current: object, expected: object) -> None:
                if self._queued_snapshot_request_id != int(ui_request_id) or self._snapshot is not snapshot:
                    return
                if current is not None and current == expected:
                    self._publish_reused_snapshot(int(ui_request_id), snapshot)
                    return
                self._queued_snapshot_request_id = -1
                self._snapshot_ui_request_id = -1
                self._snapshot_file_identities = None
                self._start_lookup(
                    selected,
                    int(ui_request_id),
                    normalized_prefab_stems,
                    bounded_scope_entry_ids,
                    components,
                    normalized_enabled_component_paths,
                )

            if recorded is None:
                # Its stamps are being taken now: those are the current ones.
                self._record_waiters.append(lambda stamps: unchanged_or_lookup(stamps, stamps))
            else:
                self._stamp_off_thread(snapshot, lambda current: unchanged_or_lookup(current, recorded))
            return True
        return self._start_lookup(
            selected,
            int(ui_request_id),
            normalized_prefab_stems,
            bounded_scope_entry_ids,
            components,
            normalized_enabled_component_paths,
        )

    def _start_lookup(
        self,
        selected: ArchiveEntryDto,
        ui_request_id: int,
        normalized_prefab_stems: tuple[str, ...],
        bounded_scope_entry_ids: tuple[int, ...],
        components: tuple[ArchiveEntryDto, ...],
        enabled_prefab_component_paths: tuple[str, ...] = (),
    ) -> bool:
        overlay_token = self._current_dmm_token()
        operation = "find_association_candidates"
        try:
            if normalized_prefab_stems and bounded_scope_entry_ids:
                request_id = self._service.resolve_entries(
                    ArchiveLookupRequest(
                        selected.session_id,
                        ArchiveLookupKind.ENTRY_IDS,
                        entry_ids=bounded_scope_entry_ids,
                        limit=max(1, len(bounded_scope_entry_ids)),
                    ),
                    ui_generation=served_ui_generation(self._service, ui_request_id),
                )
                operation = "resolve_preferred_prefabs"
            else:
                request_id = self._service.find_association_candidates(
                    ArchiveAssociationRequest(
                        selected.session_id,
                        selected.entry_id,
                        limit=MAX_ARCHIVE_PREVIEW_DEPENDENCIES,
                        purpose=ArchiveAssociationPurpose.PREVIEW,
                    ),
                    ui_generation=served_ui_generation(self._service, ui_request_id),
                )
        except Exception as exc:
            self.failed.emit(int(ui_request_id), str(exc))
            return False
        self._pending = _PendingPreviewDependencies(
            overlay_token=overlay_token,
            request_id=str(request_id),
            operation=operation,
            ui_request_id=int(ui_request_id),
            selected=selected,
            preferred_prefab_stems=normalized_prefab_stems,
            scope_entry_ids=bounded_scope_entry_ids,
            requested_component_entries=components,
            component_entries=components,
            enabled_prefab_component_paths=enabled_prefab_component_paths,
            candidates={entry.entry_id: entry for entry in components},
        )
        self.progress.emit(int(ui_request_id), "finding_files", 0, 0)
        return True

    def cancel(self, *, clear_snapshot: bool = False) -> None:
        self._record_waiters.clear()
        if self._queued_snapshot_request_id >= 0:
            self._snapshot_ui_request_id = -1
        self._queued_snapshot_request_id = -1
        pending = self._pending
        self._pending = None
        if pending is not None:
            try:
                self._service.cancel(pending.request_id)
            except (AttributeError, RuntimeError):
                pass
        if clear_snapshot:
            self._snapshot = None
            self._recording_snapshot = None
            self._snapshot_ui_request_id = -1
            self._snapshot_reuse_key = None
            self._snapshot_file_identities = None
            pinned = self._snapshots_by_identity.get(self._pinned_identity) if self._pinned_identity else None
            self._snapshots_by_identity.clear()
            if pinned is not None:
                self._snapshots_by_identity[self._pinned_identity] = pinned

    def _handle_batch(self, request_id: str, operation: str, payload: object) -> None:
        pending = self._matching_pending(request_id, operation)
        if pending is None:
            return
        if pending.operation == "resolve_preferred_prefabs":
            if not self._accept_preferred_prefabs(pending, payload):
                self._fail_pending("The archive worker returned invalid prepared preview dependencies.")
            return
        if pending.operation == "resolve_enabled_prefab_components":
            if not self._accept_enabled_prefab_component_payload(pending, payload):
                self._fail_pending("The archive worker returned invalid prepared preview dependencies.")
            return
        if pending.operation == "find_association_candidates":
            if not self._accept_payload(pending, payload):
                self._fail_pending("The archive worker returned preview candidates for the wrong entry.")
            return
        if pending.operation == "prepare_entries" and not self._accept_prepared_batch(pending, payload):
            self._fail_pending("The archive worker returned invalid prepared preview dependencies.")

    def _handle_result(self, request_id: str, operation: str, payload: object) -> None:
        pending = self._matching_pending(request_id, operation)
        if pending is None:
            return
        if pending.operation == "resolve_preferred_prefabs":
            if not self._accept_preferred_prefabs(pending, payload):
                self._fail_pending("The archive worker returned invalid prepared preview dependencies.")
                return
            self._start_association_lookup(pending)
            return
        if pending.operation == "resolve_enabled_prefab_components":
            if not self._accept_enabled_prefab_component_payload(pending, payload):
                self._fail_pending("The archive worker returned invalid prepared preview dependencies.")
                return
            self._commit_resolved_enabled_prefab_components(pending)
            self._advance_after_enabled_prefab_components(pending)
            return
        if pending.operation == "find_association_candidates":
            if not self._accept_payload(pending, payload):
                self._fail_pending("The archive worker returned preview candidates for the wrong entry.")
                return
            if pending.truncated:
                if self._needs_complete_dependencies(pending):
                    self._fail_pending(
                        "This choice has incomplete or ambiguous dependencies."
                    )
                    return
                self._settle_for_found_dependencies(pending)
            if (
                pending.association_index == 0
                and self._resolve_or_advance_after_primary_association(pending)
            ):
                return
            self._advance_after_enabled_prefab_components(pending)
            return
        if pending.operation != "prepare_entries" or not self._accept_prepared_batch(pending, payload):
            self._fail_pending("The archive worker returned invalid prepared preview dependencies.")
            return
        for unreadable in pending.unreadable:
            if unreadable.entry_id == pending.selected.entry_id or (
                self._needs_complete_dependencies(pending)
                and Path(unreadable.path).suffix.casefold() != ".dds"
            ):
                self._fail_pending(f"{unreadable.path}: {unreadable.message}")
                return
            pending.candidates.pop(unreadable.entry_id, None)
        expected_ids = {pending.selected.entry_id, *pending.candidates}
        if set(pending.prepared) != expected_ids:
            self._fail_pending("The archive worker did not prepare every bounded preview dependency.")
            return
        snapshot = ArchivePreviewDependencySet.from_dtos(
            pending.selected,
            tuple(pending.candidates.values()),
            total_candidates=pending.total_candidates,
            truncated=pending.truncated,
            prepared=pending.prepared,
            secondary_index_pending=pending.secondary_index_pending,
        )
        if pending.unreadable:
            snapshot = replace(snapshot, unreadable=pending.unreadable)
        if self._find_dmm_added_files_off_thread(pending, snapshot):
            return  # published by _dmm_added_done
        self._pending = None
        self._publish_snapshot(pending, snapshot)

    def _publish_snapshot(self, pending: _PendingPreviewDependencies, snapshot: ArchivePreviewDependencySet) -> None:
        if pending.overlay_token != self._current_dmm_token():
            self.cancel(clear_snapshot=True)
            self.failed.emit(pending.ui_request_id, "The archive catalogue changed while preparing the item set.")
            return
        self._dmm_token = pending.overlay_token
        self._snapshot = snapshot
        self._snapshot_ui_request_id = pending.ui_request_id
        self._snapshot_reuse_key = (
            pending.selected,
            pending.preferred_prefab_stems,
            pending.scope_entry_ids,
            pending.requested_component_entries,
            pending.enabled_prefab_component_paths,
        )
        self._snapshot_file_identities = None
        self._recording_snapshot = snapshot
        self._record_waiters = []

        def record(stamps: object) -> None:
            if self._recording_snapshot is not snapshot:
                return
            self._recording_snapshot = None
            waiters, self._record_waiters = self._record_waiters, []
            if self._snapshot is snapshot:
                self._snapshot_file_identities = stamps
            for waiter in waiters:
                waiter(stamps)

        self._stamp_off_thread(snapshot, record)
        self._remember_snapshot(snapshot)
        self.ready.emit(pending.ui_request_id, snapshot)

    def _find_dmm_added_files_off_thread(self, pending: _PendingPreviewDependencies,
                                         snapshot: ArchivePreviewDependencySet) -> bool:
        """Look for the files DMM adds that this set's DMM files name, on a worker (experimental).

        True when the search started; the set is published when it ends, unless a
        newer request or a cancel came first. The search reads and copies files, so
        it never runs on the UI thread.
        """
        if not self._dmm_overlay or len(snapshot.entries) >= MAX_ARCHIVE_PREVIEW_ENTRIES:
            return False
        from cdmw.services.dmm_runtime_mount import current_overlay, is_dmm_note

        overlay = current_overlay()
        if not overlay.enabled or not any(is_dmm_note(entry.prepared_note) for entry in snapshot.entries):
            return False
        session_lookup = getattr(self._service, "session", None)
        session = session_lookup(snapshot.session_id) if callable(session_lookup) else None
        game_root = str(getattr(session, "package_root", "") or "")
        if not game_root:
            return False
        pending.operation = "dmm_added_files"
        relay = self._dmm_relay

        def run() -> None:
            added = self._dmm_added_files(game_root, snapshot)
            try:
                relay.done.emit(pending, snapshot, added)
            except RuntimeError:
                pass  # the provider was deleted meanwhile

        threading.Thread(target=run, name="preview-dependency-dmm-added", daemon=True).start()
        return True

    @staticmethod
    def _dmm_added_files(game_root: str, snapshot: ArchivePreviewDependencySet) -> tuple[ArchiveEntry, ...]:
        from cdmw.services.dmm_runtime_mount import added_dependency_entries

        try:
            added = added_dependency_entries(game_root, snapshot.entries)
        except (OSError, ValueError):
            return ()
        room = MAX_ARCHIVE_PREVIEW_ENTRIES - len(snapshot.entries)
        return tuple(added[:max(0, room)])

    def _dmm_added_done(self, pending: object, snapshot: object, added: object) -> None:
        if self._pending is not pending or getattr(pending, "operation", "") != "dmm_added_files":
            return  # a newer request or a cancel came first
        self._pending = None
        self._publish_snapshot(pending, snapshot.with_added_entries(tuple(added or ())))

    @property
    def stamping(self) -> bool:
        """Whether a stamp job's answer is still awaited (tests wait on it)."""

        return bool(self._stamp_jobs)

    def record_stamps(self, snapshot, then) -> None:
        """Share a pending initial read, otherwise take fresh stamps for an independent owner."""
        if self._recording_snapshot is snapshot:
            self._record_waiters.append(then)
        else:
            self._stamp_off_thread(snapshot, then)

    def verify_stamps(self, entries, then) -> None:
        from types import SimpleNamespace
        self._stamp_off_thread(SimpleNamespace(entries=entries), then)

    def _stamp_off_thread(self, snapshot: ArchivePreviewDependencySet, then) -> None:
        """Take ``snapshot``'s file stamps on a worker; ``then(stamps)`` runs on the UI
        thread unless a newer snapshot, request or cancel came first."""

        self._stamp_job_id += 1
        generation, relay = self._stamp_job_id, self._stamp_relay
        self._stamp_jobs[generation] = then

        def run() -> None:
            stamps = self._snapshot_file_stamps(snapshot)
            try:
                relay.done.emit(generation, stamps)
            except RuntimeError:
                pass  # the provider was deleted meanwhile

        threading.Thread(target=run, name="preview-dependency-stamps", daemon=True).start()

    def _stamp_job_done(self, generation: int, stamps: object) -> None:
        then = self._stamp_jobs.pop(int(generation), None)
        if then is not None:
            then(stamps)

    @staticmethod
    def _snapshot_file_stamps(snapshot: ArchivePreviewDependencySet) -> dict[Path, tuple[int, ...]] | None:
        paths: set[Path] = set()
        for entry in snapshot.entries:
            paths.update((Path(entry.pamt_path), Path(entry.paz_file)))
            if entry.prepared_path is None:
                return None
            paths.add(Path(entry.prepared_path))
            for artifact in (entry.content_analysis_json_path, entry.content_analysis_text_path):
                if artifact is not None:
                    paths.add(Path(artifact))
        stamps: dict[Path, tuple[int, ...]] = {}
        try:
            for path in paths:
                identity = path.stat()
                if not S_ISREG(identity.st_mode):
                    return None
                stamps[path] = (
                    identity.st_dev, identity.st_ino, identity.st_size, identity.st_mtime_ns,
                )
        except OSError:
            return None
        return stamps

    def _publish_reused_snapshot(self, ui_request_id: int, snapshot: ArchivePreviewDependencySet) -> None:
        if (
            self._queued_snapshot_request_id != ui_request_id
            or self._snapshot is not snapshot
            or self._pending is not None
        ):
            return
        self._queued_snapshot_request_id = -1
        if self._dmm_state_changed():
            self.cancel(clear_snapshot=True)
            self.failed.emit(ui_request_id, "The archive catalogue changed while preparing the item set.")
            return
        self.ready.emit(ui_request_id, snapshot)

    def _remember_snapshot(self, snapshot: ArchivePreviewDependencySet) -> None:
        identity = snapshot.selected_entry.identity
        self._snapshots_by_identity[identity] = snapshot
        self._snapshots_by_identity.move_to_end(identity)
        while len(self._snapshots_by_identity) > MAX_ARCHIVE_PREVIEW_SNAPSHOTS:
            evicted = next(
                (
                    key
                    for key in self._snapshots_by_identity
                    if key != self._pinned_identity
                ),
                None,
            )
            if evicted is None:
                # Only the pin is left and it still exceeds the bound, which cannot
                # happen with a bound above one, but never spin here if it does.
                break
            del self._snapshots_by_identity[evicted]

    def _handle_failure(self, request_id: str, error: object) -> None:
        pending = self._pending
        if pending is None or pending.request_id != str(request_id):
            return
        if pending.operation == "resolve_enabled_prefab_components":
            self._advance_after_enabled_prefab_components(pending)
            return
        message = str(getattr(error, "message", "") or error or "Archive preview lookup failed.")
        if pending.operation == "find_association_candidates" and not self._needs_complete_dependencies(pending):
            # The lookup of related files failed; the file itself can still be shown.
            pending.candidates.clear()
            self._settle_for_found_dependencies(pending)
            self._start_dependency_preparation(pending)
            return
        self._fail_pending(message)

    def _handle_cancelled(self, request_id: str) -> None:
        pending = self._pending
        if pending is not None and pending.request_id == str(request_id):
            self._pending = None
            # Our own cancel clears pending before cancelling the request. An
            # external cancellation must release the caller's waiting slot too.
            self.failed.emit(pending.ui_request_id, "Character preview preparation was cancelled.")

    def _handle_progress(self, request_id: str, update: object) -> None:
        pending = self._pending
        if pending is not None and pending.request_id == str(request_id):
            stage = "preparing_files" if pending.operation == "prepare_entries" else "finding_files"
            self.progress.emit(pending.ui_request_id, stage, update.completed, update.total)

    def _matching_pending(
        self,
        request_id: str,
        operation: str,
    ) -> _PendingPreviewDependencies | None:
        pending = self._pending
        expected_operation = {
            "resolve_preferred_prefabs": "resolve_entries",
            "resolve_enabled_prefab_components": "resolve_entries",
            "find_association_candidates": "find_association_candidates",
            "prepare_entries": "prepare_entry",
        }.get(pending.operation, "prepare_entry") if pending is not None else ""
        if (
            pending is None
            or pending.request_id != str(request_id)
            or str(operation) != expected_operation
        ):
            return None
        return pending

    @staticmethod
    def _store_preferred_enabled_component(
        matches: dict[str, ArchiveEntryDto],
        candidate: ArchiveEntryDto,
        wanted_paths: set[str],
    ) -> None:
        if candidate.extension.casefold() not in ARCHIVE_MESH_EXTENSIONS:
            return
        key = _normalized(candidate.path)
        if not key or key not in wanted_paths:
            return
        existing = matches.get(key)
        if existing is None or (
            bool(getattr(candidate, "is_active_override", False))
            and not bool(getattr(existing, "is_active_override", False))
        ):
            matches[key] = candidate

    def _resolve_or_advance_after_primary_association(
        self,
        pending: _PendingPreviewDependencies,
    ) -> bool:
        if pending.enabled_prefab_components_resolved or not pending.enabled_prefab_component_paths:
            return False
        pending.enabled_prefab_components_resolved = True
        existing_ids = {pending.selected.entry_id, *(entry.entry_id for entry in pending.component_entries)}
        existing_paths = {_normalized(entry.path) for entry in pending.component_entries}
        wanted = {
            path for path in pending.enabled_prefab_component_paths
            if path not in existing_paths
        }
        if not wanted:
            return False
        matched: dict[str, ArchiveEntryDto] = {}
        for candidate in pending.candidates.values():
            if candidate.entry_id not in existing_ids:
                self._store_preferred_enabled_component(matched, candidate, wanted)
        components = list(pending.component_entries)
        missing_paths: list[str] = []
        for path_key in pending.enabled_prefab_component_paths:
            if path_key in existing_paths:
                continue
            dto = matched.get(path_key)
            if dto is not None and dto.entry_id not in existing_ids and len(components) < 32:
                components.append(dto)
                existing_ids.add(dto.entry_id)
                existing_paths.add(path_key)
            elif dto is None:
                missing_paths.append(path_key)
        pending.component_entries = tuple(components)
        if (
            not missing_paths
            or len(components) >= 32
            or not callable(getattr(self._service, "resolve_entries", None))
        ):
            return False
        try:
            request_id = self._service.resolve_entries(
                ArchiveLookupRequest(
                    pending.selected.session_id,
                    ArchiveLookupKind.EXACT_PATHS,
                    values=tuple(missing_paths),
                    limit=min(256, max(1, len(missing_paths) * 8)),
                ),
                ui_generation=served_ui_generation(self._service, pending.ui_request_id),
            )
        except Exception:
            return False
        pending.request_id = str(request_id)
        pending.operation = "resolve_enabled_prefab_components"
        pending.pending_enabled_prefab_matches = {}
        return True

    def _accept_enabled_prefab_component_payload(
        self,
        pending: _PendingPreviewDependencies,
        payload: object,
    ) -> bool:
        if not isinstance(payload, ArchiveLookupResult) or payload.session_id != pending.selected.session_id:
            return False
        wanted = set(pending.enabled_prefab_component_paths)
        for candidate in payload.entries:
            if candidate.session_id != pending.selected.session_id:
                return False
            self._store_preferred_enabled_component(pending.pending_enabled_prefab_matches, candidate, wanted)
        return True

    def _commit_resolved_enabled_prefab_components(self, pending: _PendingPreviewDependencies) -> None:
        existing_ids = {pending.selected.entry_id, *(entry.entry_id for entry in pending.component_entries)}
        existing_paths = {_normalized(entry.path) for entry in pending.component_entries}
        components = list(pending.component_entries)
        for path_key in pending.enabled_prefab_component_paths:
            if len(components) >= 32:
                break
            if path_key in existing_paths:
                continue
            dto = pending.pending_enabled_prefab_matches.get(path_key)
            if dto is None or dto.entry_id in existing_ids:
                continue
            pending.candidates.setdefault(dto.entry_id, dto)
            components.append(dto)
            existing_ids.add(dto.entry_id)
            existing_paths.add(path_key)
        pending.component_entries = tuple(components)

    def _advance_after_enabled_prefab_components(self, pending: _PendingPreviewDependencies) -> None:
        if pending.association_index < len(pending.component_entries):
            pending.association_index += 1
            self._start_association_lookup(pending)
            return
        self._prioritize_model_property_prefabs(pending)
        self._start_dependency_preparation(pending)

    @staticmethod
    def _accept_payload(pending: _PendingPreviewDependencies, payload: object) -> bool:
        if not isinstance(payload, ArchiveAssociationResult):
            return False
        owner = pending.component_entries[pending.association_index - 1] if pending.association_index else pending.selected
        if payload.session_id != pending.selected.session_id or payload.entry_id != owner.entry_id:
            return False
        for candidate in payload.candidates:
            if candidate.session_id != pending.selected.session_id:
                return False
            if candidate.entry_id != pending.selected.entry_id:
                pending.candidates.setdefault(candidate.entry_id, candidate)
        if len(pending.candidates) > MAX_ARCHIVE_PREVIEW_DEPENDENCIES:
            return False
        pending.total_candidates = max(len(pending.candidates), pending.total_candidates, int(payload.total_candidates))
        pending.truncated = pending.truncated or bool(payload.truncated)
        pending.secondary_index_pending = (
            pending.secondary_index_pending or bool(payload.secondary_index_pending)
        )
        return True

    @staticmethod
    def _accept_prepared_batch(
        pending: _PendingPreviewDependencies,
        payload: object,
    ) -> bool:
        if (
            not isinstance(payload, PrepareEntriesResult)
            or payload.session_id != pending.selected.session_id
        ):
            return False
        expected_ids = {pending.selected.entry_id, *pending.candidates}
        if payload.requested != len(expected_ids) or payload.prepared + len(payload.unreadable) != len(expected_ids):
            return False
        pending.unreadable = payload.unreadable
        for item in payload.items:
            if (
                item.entry.session_id != pending.selected.session_id
                or item.entry.entry_id not in expected_ids
            ):
                return False
            pending.prepared.setdefault(item.entry.entry_id, item)
        return True

    @staticmethod
    def _accept_preferred_prefabs(
        pending: _PendingPreviewDependencies,
        payload: object,
    ) -> bool:
        if not isinstance(payload, ArchiveLookupResult) or payload.session_id != pending.selected.session_id:
            return False
        preferred = set(pending.preferred_prefab_stems)
        scope_ids = set(pending.scope_entry_ids)
        for candidate in payload.entries:
            if (
                candidate.entry_id in scope_ids
                and candidate.extension.casefold() == ".prefab"
                and Path(candidate.path).stem.casefold() in preferred
            ):
                pending.candidates.setdefault(candidate.entry_id, candidate)
        return True

    @staticmethod
    def _prioritize_model_property_prefabs(pending: _PendingPreviewDependencies) -> None:
        if not pending.preferred_prefab_stems or not pending.candidates:
            return
        ranks = {
            stem: index
            for index, stem in enumerate(pending.preferred_prefab_stems)
        }
        ordered = sorted(
            enumerate(pending.candidates.values()),
            key=lambda pair: (
                ranks.get(
                    Path(pair[1].path).stem.casefold(),
                    len(ranks),
                )
                if pair[1].extension.casefold() == ".prefab"
                else len(ranks),
                pair[0],
            ),
        )
        pending.candidates = {candidate.entry_id: candidate for _index, candidate in ordered}

    @staticmethod
    def _needs_complete_dependencies(pending: _PendingPreviewDependencies) -> bool:
        return bool(pending.component_entries) or (
            str(pending.selected.extension or "").casefold() in ARCHIVE_MESH_EXTENSIONS
        )

    @staticmethod
    def _settle_for_found_dependencies(pending: _PendingPreviewDependencies) -> None:
        """Go on with what an incomplete lookup found, unless that is a long, arbitrary cut."""

        if len(pending.candidates) > MAX_BEST_EFFORT_PREVIEW_DEPENDENCIES:
            pending.candidates.clear()
        pending.total_candidates = len(pending.candidates)
        pending.truncated = False

    def _start_dependency_preparation(self, pending: _PendingPreviewDependencies) -> None:
        entry_ids = (pending.selected.entry_id, *pending.candidates)
        try:
            request_id = self._service.prepare_entries(
                PrepareEntriesRequest(
                    pending.selected.session_id,
                    entry_ids,
                    content_analysis_entry_id=pending.selected.entry_id if self._include_content_analysis else None,
                    allow_unreadable=(
                        self._allow_unreadable_textures or not self._needs_complete_dependencies(pending)
                    ),
                ),
                ui_generation=served_ui_generation(self._service, pending.ui_request_id),
                **({} if self._dmm_overlay else {"dmm_overlay": False}),
            )
        except Exception as exc:
            self._fail_pending(str(exc))
            return
        pending.request_id = str(request_id)
        pending.operation = "prepare_entries"
        self.progress.emit(pending.ui_request_id, "preparing_files", 0, len(entry_ids))

    def _start_association_lookup(self, pending: _PendingPreviewDependencies) -> None:
        owner = pending.component_entries[pending.association_index - 1] if pending.association_index else pending.selected
        try:
            request_id = self._service.find_association_candidates(
                ArchiveAssociationRequest(
                    pending.selected.session_id,
                    owner.entry_id,
                    limit=max(
                        1,
                        MAX_ARCHIVE_PREVIEW_DEPENDENCIES
                        - (len(pending.candidates) if not pending.association_index else 0),
                    ),
                    purpose=ArchiveAssociationPurpose.PREVIEW,
                ),
                ui_generation=served_ui_generation(self._service, pending.ui_request_id),
            )
        except Exception as exc:
            self._fail_pending(str(exc))
            return
        pending.request_id = str(request_id)
        pending.operation = "find_association_candidates"

    def _fail_pending(self, message: str) -> None:
        pending = self._pending
        self._pending = None
        if pending is not None:
            try:
                self._service.cancel(pending.request_id)
            except (AttributeError, RuntimeError):
                pass
            self.failed.emit(pending.ui_request_id, str(message))


def _normalized(value: str) -> str:
    return str(value or "").replace("\\", "/").strip("/").casefold()


__all__ = [
    "ArchivePreviewDependencySet",
    "ArchiveRemotePreviewDependencyProvider",
    "MAX_ARCHIVE_PREVIEW_DEPENDENCIES",
    "MAX_ARCHIVE_PREVIEW_ENTRIES",
    "MAX_ARCHIVE_PREVIEW_SNAPSHOTS",
    "MAX_BEST_EFFORT_PREVIEW_DEPENDENCIES",
]
