"""Shared archive-group overlay package writer."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Iterable, Optional, Sequence, Tuple

from cdmw.core.archive_overlay import OverlayFile, build_overlay_archive
from cdmw.core.atomic_file import atomic_write_bytes
from cdmw.core.papgt_format import is_compact_papgt, papgt_with_directory
from cdmw.domain.archives.mutation import ArchiveAddRequest, ArchivePatchRequest
from cdmw.domain.archives.safety import safe_archive_output_path
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.services.archive_overlay_install import _processed_payload


@dataclass(frozen=True, slots=True)
class ArchiveOverlayPackageResult:
    package_root: Path
    group: str
    file_count: int
    payload_bytes: int
    paths: Tuple[str, ...]
    metadata_files: Tuple[str, ...]
    mount_list_written: bool
    target_game: dict = field(default_factory=dict)


def _safe_overlay_package_output_path(
    root: Path,
    relative: str,
    *,
    single_component: bool = False,
) -> Path:
    try:
        return safe_archive_output_path(
            root,
            relative,
            error_message="",
            single_component=single_component,
        )
    except ValueError as exc:
        raise ValueError(f"Overlay package metadata path escapes the package: {relative}") from exc


def export_archive_overlay_package(
    requests: Sequence[ArchivePatchRequest],
    additions: Sequence[ArchiveAddRequest] = (),
    *,
    package_root: Path,
    group: str = "",
    game_root: Optional[Path] = None,
    metadata_files: Iterable[tuple[str, bytes]] = (),
    for_dmm: bool = False,
    on_log: Optional[Callable[[str], None]] = None,
    stop_event: threading.Event | None = None,
    compatibility=None,
    record_compatibility: bool = True,
) -> ArchiveOverlayPackageResult:
    """Write one archive group; DMM owns texture registration for its packages."""

    root = Path(package_root)
    metadata_files = tuple(metadata_files)
    from cdmw.core.mod_compatibility import capture_patch_compatibility, write_compatibility
    if compatibility is None:
        compatibility = capture_patch_compatibility(requests, additions, game_root=game_root,
            metadata_files=metadata_files, stop_event=stop_event)
    if for_dmm:
        compatibility = replace(compatibility,
            files=tuple(row for row in compatibility.files if row["path"] != "meta/0.pathc"),
            originals={path: data for path, data in compatibility.originals.items() if path != "meta/0.pathc"})
    files: dict[str, OverlayFile] = {}
    for request in requests:
        raise_if_cancelled(stop_event, "Overlay package export cancelled while composing patches.")
        entry = request.entry
        path = str(entry.path).replace("\\", "/").strip("/")
        files[path] = OverlayFile(
            path=path,
            payload=_processed_payload(
                request.payload_data,
                compression_type=int(entry.compression_type),
                encrypted=bool(entry.encrypted),
                basename=str(entry.basename),
            ),
            orig_size=len(request.payload_data),
            flags=int(entry.flags),
        )
    for addition in additions:
        raise_if_cancelled(stop_event, "Overlay package export cancelled while composing additions.")
        path = str(addition.path).replace("\\", "/").strip("/")
        files[path] = OverlayFile(
            path=path,
            payload=_processed_payload(
                addition.payload_data,
                compression_type=int(addition.compression_type),
                encrypted=bool(addition.encryption_type),
                basename=str(addition.basename),
            ),
            orig_size=len(addition.payload_data),
            flags=int(addition.flags),
        )
    if not files:
        raise ValueError("An archive overlay package needs at least one file.")

    # DMM recognises 0036 inside a package as a standalone overlay and chooses its
    # installed destination itself. Other numeric names (e.g. a free game slot
    # 0042) take its group-replacement path, which drops additions absent from
    # vanilla. The live install's free-slot allocator is not a package format.
    name = str(group or "0036")
    directory = _safe_overlay_package_output_path(
        root,
        name,
        single_component=True,
    )
    prepared_metadata: list[tuple[Path, str, bytes]] = []
    for relative, payload in metadata_files:
        raise_if_cancelled(stop_event, "Overlay package export cancelled before metadata publication.")
        target = _safe_overlay_package_output_path(root, str(relative))
        normalized = target.relative_to(root).as_posix()
        if for_dmm and normalized.casefold() == "meta/0.pathc":
            continue
        prepared_metadata.append((target, normalized, bytes(payload)))

    built = build_overlay_archive(sorted(files.values(), key=lambda item: item.path), on_log=on_log, stop_event=stop_event)
    raise_if_cancelled(stop_event, "Overlay package export cancelled before publishing.")
    directory.mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(directory / "0.paz", built.paz_bytes)
    atomic_write_bytes(directory / "0.pamt", built.pamt_bytes)
    if for_dmm:
        # Staging can contain a previous export. Remove its registry before filing
        # history for the published bytes; DMM registers the archived DDS files.
        registry = _safe_overlay_package_output_path(root, "meta/0.pathc")
        registry.unlink(missing_ok=True)

    mount_written = False
    if game_root is not None:
        source = Path(game_root) / "meta" / "0.papgt"
        # The October 2026 mount list is signed and cannot take another directory;
        # DMM 1.0 serves the group's files by path and needs no list in the package.
        current = source.read_bytes() if source.is_file() else b""
        if current and not is_compact_papgt(current):
            mounted = papgt_with_directory(current, name, built.pamt_checksum, first=True)
            (root / "meta").mkdir(parents=True, exist_ok=True)
            atomic_write_bytes(root / "meta" / "0.papgt", mounted)
            mount_written = True

    written: list[str] = []
    for target, normalized, payload in prepared_metadata:
        raise_if_cancelled(stop_event, "Overlay package export cancelled before metadata publication.")
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(target, payload)
        written.append(normalized)
    if record_compatibility:
        written.extend(path.name for path in write_compatibility(root, compatibility, stop_event=stop_event))

    if on_log is not None:
        on_log(
            f"Wrote {name}/0.pamt and 0.paz: {len(files)} file(s), "
            f"{len(built.paz_bytes):,} bytes."
        )
    return ArchiveOverlayPackageResult(
        package_root=root,
        group=name,
        file_count=len(files),
        payload_bytes=len(built.paz_bytes),
        paths=tuple(sorted(files)),
        metadata_files=tuple(written),
        mount_list_written=mount_written,
        target_game=compatibility.target_game,
    )


__all__ = ["ArchiveOverlayPackageResult", "export_archive_overlay_package"]
