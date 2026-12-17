"""Read dependencies pinned to a New Item snapshot and its exported plan."""
from __future__ import annotations

import hashlib
import re
import threading
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.models import ArchiveEntry


class StaleNewItemSource(ValueError):
    pass


def _archive_path(path) -> Path:
    # The parser shares a few hundred immutable paths across millions of entries.
    # Rebuilding each Path also discards its cached hash during set comparisons.
    return path if isinstance(path, Path) else Path(path)


def _entry_coordinates(entry):
    return (str(entry.path).replace('\\', '/'), _archive_path(entry.pamt_path), _archive_path(entry.paz_file),
            entry.offset, entry.comp_size, entry.orig_size, entry.flags, entry.paz_index)


@dataclass(frozen=True)
class ArchiveCatalogue(Sequence[ArchiveEntry]):
    """A parsed listing and the exact immutable index witnesses that selected it."""
    entries: tuple[ArchiveEntry, ...]
    indexes: tuple[tuple[Path, str], ...]

    def __len__(self):
        return len(self.entries)

    def __getitem__(self, index):
        return self.entries[index]


def _stamp(path: Path):
    try:
        stat = path.stat()
        return stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns
    except FileNotFoundError:
        return None


def _validate_indexes(indexes, stop_event=None):
    for path, expected in indexes:
        raise_if_cancelled(stop_event, "Archive index check cancelled.")
        checksum = hashlib.sha256()
        try:
            with path.open('rb') as source:
                while chunk := source.read(1024 * 1024):
                    raise_if_cancelled(stop_event, "Archive index check cancelled.")
                    checksum.update(chunk)
        except OSError as exc:
            raise StaleNewItemSource(f"Source index cannot be read: {path}.") from exc
        if checksum.hexdigest() != expected:
            raise StaleNewItemSource(f"Source index changed since parsing: {path}. Read the archives again.")


@dataclass(frozen=True)
class PayloadRevision:
    entry: ArchiveEntry
    sha256: str


@dataclass(frozen=True)
class SourceRevision:
    payloads: tuple[PayloadRevision, ...]
    files: tuple[tuple[Path, object], ...]
    reader: Callable[[ArchiveEntry], bytes]
    indexes: tuple[tuple[Path, str], ...] = ()
    catalogue_files: tuple[Path, ...] = ()
    reference_closure_complete: bool = False

    @property
    def content_files(self):
        """Explicit inputs and read carriers, excluding listing-only witnesses."""
        catalogue = set(self.catalogue_files)
        return tuple((path, stamp) for path, stamp in self.files if path not in catalogue)

    def validate(self, stop_event=None) -> None:
        for path, stamp in self.files:
            raise_if_cancelled(stop_event, "New item source check cancelled.")
            if _stamp(path) != stamp:
                raise StaleNewItemSource(f"Source changed: {path}. Read the archives and build the plan again.")
        _validate_indexes(self.indexes, stop_event)
        for source in self.payloads:
            raise_if_cancelled(stop_event, "New item source check cancelled.")
            if hashlib.sha256(self.reader(source.entry)).hexdigest() != source.sha256:
                raise StaleNewItemSource(f"Source changed: {source.entry.path}. Build the plan again.")
        # A writer racing a payload read must also invalidate the check.
        for path, stamp in self.files:
            if _stamp(path) != stamp:
                raise StaleNewItemSource(f"Source changed during validation: {path}. Build the plan again.")
        _validate_indexes(self.indexes, stop_event)

    def manifest(self):
        return [{"path": p.entry.path, "archive": str(p.entry.pamt_path), "sha256": p.sha256}
                for p in self.payloads]


class SourceTracker:
    """Records actual reads, including lazily decoded optional authoring tables."""

    def __init__(self, reader):
        self.reader = reader
        self._files = {}
        self._payloads = {}
        self._indexes = {}
        self._catalogue_files = set()
        self._reference_closure_complete = None
        self._lock = threading.RLock()

    def pin_file(self, path: Path):
        path = Path(path)
        with self._lock:
            current = _stamp(path)
            prior = self._files.setdefault(path, current)
            if prior != current:
                raise StaleNewItemSource(f"Source changed while reading: {path}.")
            self._catalogue_files.discard(path)

    def pin_catalogue_file(self, path: Path):
        """Retain listing freshness without claiming the whole file was consumed.

        An explicit pin or payload read always promotes this to a content input.
        The final launch still checks and pins catalogue-only file metadata.
        """
        path = Path(path)
        with self._lock:
            known = path in self._files
            catalogue_only = path in self._catalogue_files
            self.pin_file(path)
            if not known or catalogue_only:
                self._catalogue_files.add(path)

    def pin_index(self, path: Path, checksum: str, stop_event=None):
        """Retain the digest computed from parsed bytes, never a replacement index."""
        path = Path(path)
        if not isinstance(checksum, str) or not re.fullmatch('[0-9a-f]{64}', checksum):
            raise ValueError('Invalid parsed archive index digest.')
        self.pin_file(path)
        with self._lock:
            if self._indexes.setdefault(path, checksum) != checksum:
                raise StaleNewItemSource(f"Source index has conflicting parsed revisions: {path}.")
        _validate_indexes(((path, checksum),), stop_event)
        self.pin_file(path)

    def parse_index(self, path: Path, *, stop_event=None):
        from cdmw.core.archive_format import parse_archive_pamt_bytes
        path = Path(path)
        raise_if_cancelled(stop_event, "Archive index read cancelled.")
        self.pin_file(path)
        data = path.read_bytes()
        entries = parse_archive_pamt_bytes(data, path, stop_event=stop_event)
        self.pin_index(path, hashlib.sha256(data).hexdigest(), stop_event)
        return entries

    def bind_catalogue(self, entries, *, stop_event=None):
        """Retain original witnesses, or verify unwitnessed entry coordinates afresh."""
        if isinstance(entries, ArchiveCatalogue):
            witnessed = {Path(path) for path, _ in entries.indexes}
            # Two million entries share about a hundred index paths; compare each distinct one.
            distinct = {id(path): path for path in (entry.pamt_path for entry in entries)}
            if any(Path(path) not in witnessed for path in distinct.values()):
                raise StaleNewItemSource("Archive catalogue omits an original index witness. Read the archives again.")
            for path, checksum in entries.indexes:
                self.pin_index(path, checksum, stop_event)
            return entries.entries
        frozen = tuple(entries)
        requested = defaultdict(set)
        for entry in frozen:
            raise_if_cancelled(stop_event, "Archive catalogue validation cancelled.")
            requested[_archive_path(entry.pamt_path)].add(_entry_coordinates(entry))
        for path, coordinates in requested.items():
            # A later digest alone cannot witness an earlier listing. Check every
            # supplied location/flag/path against the exact bytes parsed now.
            actual = {_entry_coordinates(entry) for entry in self.parse_index(path, stop_event=stop_event)}
            if not coordinates.issubset(actual):
                raise StaleNewItemSource(f"Source index no longer matches its catalogue: {path}. Read the archives again.")
        return frozen

    def validate_indexes(self, stop_event=None):
        with self._lock:
            indexes = tuple(self._indexes.items())
        _validate_indexes(indexes, stop_event)

    def record_reference_closure(self, complete: bool):
        """Record a finished traversal; one unknown boundary keeps full guards."""
        with self._lock:
            self._reference_closure_complete = complete is True and self._reference_closure_complete is not False

    def fork(self, reader, *, include_reads=False):
        """Give a derived snapshot independent reads with the same parsed indexes."""
        result = SourceTracker(reader)
        with self._lock:
            result._indexes = dict(self._indexes)
            if include_reads:
                result._files = dict(self._files)
                result._payloads = {key: replace(value, entry=replace(value.entry))
                                    for key, value in self._payloads.items()}
                result._catalogue_files = set(self._catalogue_files)
                result._reference_closure_complete = self._reference_closure_complete
            else:
                result._files = {path: self._files[path] for path in self._indexes}
        return result

    def read(self, entry):
        entry = replace(entry)
        paths = (Path(entry.pamt_path), Path(entry.paz_file))
        for path in paths:
            self.pin_file(path)
        data = bytes(self.reader(entry))
        for path in paths:
            self.pin_file(path)
        revision = PayloadRevision(entry, hashlib.sha256(data).hexdigest())
        with self._lock:
            key = entry.identity
            prior = self._payloads.setdefault(key, revision)
            if prior.sha256 != revision.sha256:
                raise StaleNewItemSource(f"Source changed while reading: {entry.path}.")
        return data

    def capture(self) -> SourceRevision:
        with self._lock:
            return SourceRevision(tuple(self._payloads.values()), tuple(self._files.items()), self.reader,
                                  tuple(self._indexes.items()), tuple(sorted(self._catalogue_files)),
                                  self._reference_closure_complete is True)

    def adopt_verified_indexes(self, verified: "SourceTracker") -> None:
        """Atomically import already-hashed index witnesses and file stamps."""
        with verified._lock:
            indexes = dict(verified._indexes)
            files = dict(verified._files)
        with self._lock:
            for path, checksum in indexes.items():
                existing = self._indexes.get(path)
                if existing is not None and existing != checksum:
                    raise StaleNewItemSource(f"Source index has conflicting parsed revisions: {path}.")
            for path, stamp in files.items():
                existing = self._files.get(path)
                if existing is not None and existing != stamp:
                    raise StaleNewItemSource(f"Source changed while reading: {path}.")
            self._indexes.update(indexes)
            self._files.update(files)
            for path in indexes:
                self._catalogue_files.discard(path)

    def restore_cached_provenance(
        self,
        *,
        pinned_files: Iterable[tuple[Path, object]],
        catalogue_files: Iterable[Path],
        payloads: Iterable[PayloadRevision],
        stop_event=None,
    ) -> None:
        """Verify live file stamps and atomically restore cached provenance."""
        validated_files: dict[Path, object] = {}
        for raw_path, expected_stamp in pinned_files:
            raise_if_cancelled(stop_event, "New item snapshot cancelled.")
            path = Path(raw_path)
            if _stamp(path) != expected_stamp:
                raise StaleNewItemSource(f"Source changed: {path}.")
            prior = validated_files.setdefault(path, expected_stamp)
            if prior != expected_stamp:
                raise StaleNewItemSource(f"Source changed while reading: {path}.")
        catalogue_set = {Path(raw_path) for raw_path in catalogue_files}
        validated_payloads: dict[object, PayloadRevision] = {}
        for revision in payloads:
            raise_if_cancelled(stop_event, "New item snapshot cancelled.")
            entry = replace(revision.entry)
            sha256 = str(revision.sha256 or "")
            if not re.fullmatch(r"[0-9a-f]{64}", sha256):
                raise StaleNewItemSource(f"Invalid cached digest for {entry.path}.")
            for source_path in (Path(entry.pamt_path), Path(entry.paz_file)):
                if source_path not in validated_files or validated_files[source_path] is None:
                    raise StaleNewItemSource(f"Missing cached file stamp for {source_path}.")
            identity = entry.identity
            prior_rev = validated_payloads.get(identity)
            if prior_rev is not None and prior_rev.sha256 != sha256:
                raise StaleNewItemSource(f"Source changed while reading: {entry.path}.")
            validated_payloads[identity] = PayloadRevision(entry, sha256)
        with self._lock:
            for path, stamp in validated_files.items():
                existing = self._files.get(path)
                if existing is not None and existing != stamp:
                    raise StaleNewItemSource(f"Source changed while reading: {path}.")
            for identity, revision in validated_payloads.items():
                existing_rev = self._payloads.get(identity)
                if existing_rev is not None and existing_rev.sha256 != revision.sha256:
                    raise StaleNewItemSource(f"Source changed while reading: {revision.entry.path}.")
            existing_files = set(self._files)
            existing_catalogue = set(self._catalogue_files)
            self._files.update(validated_files)
            for path in validated_files:
                if path in catalogue_set:
                    if path not in existing_files or path in existing_catalogue:
                        self._catalogue_files.add(path)
                else:
                    self._catalogue_files.discard(path)
            self._payloads.update(validated_payloads)

    def files_changed(self) -> bool:
        """Cheap worker-side invalidation before any cached planning data is reused."""
        with self._lock:
            return any(_stamp(path) != stamp for path, stamp in self._files.items())

