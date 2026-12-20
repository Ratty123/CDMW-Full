"""Read-only discovery and virtual-path inference for standalone local mesh files.

Opens bare or custom non-vanilla ``.pac``, ``.pam``, and ``.pamlod`` files directly
from disk without requiring vanilla game archives or a DMM runtime mount. Local
material sidecars, textures, and sibling skeletons are discovered with bounded
reads while symlinks are ignored, and optional archive enrichment can supply any
remaining vanilla dependencies when game archives are loaded.
"""

from __future__ import annotations

import hashlib
import os
import threading
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from cdmw.domain.archives.constants import ARCHIVE_MESH_EXTENSIONS
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.models import ArchiveEntry

LOCAL_MESH_NOTE_PREFIX = "Local mesh file"
LOCAL_SYNTHETIC_PREFIX = "local/"
MAX_LOCAL_MESH_BYTES = 64 * 1024 * 1024
MAX_LOCAL_DEPENDENCIES = 256
MAX_LOCAL_DEPENDENCY_BYTES = 512 * 1024 * 1024
_MAX_SCAN_ENTRIES = 8_192

_KNOWN_GAME_ROOT_DIRS = frozenset({
    "animation",
    "bg",
    "character",
    "common",
    "effect",
    "item",
    "monster",
    "npc",
    "object",
    "prefab",
    "sound",
    "ui",
    "weapon",
    "world",
})


def is_local_mesh_entry(entry: object) -> bool:
    """True when ``entry`` represents a loose mesh opened directly from disk."""

    note = str(getattr(entry, "prepared_note", "") or "").strip()
    return bool(getattr(entry, "local_source_path", None)) or note.startswith(LOCAL_MESH_NOTE_PREFIX)


def local_mesh_original(entry: object) -> Path | None:
    if not is_local_mesh_entry(entry):
        return None
    return getattr(entry, "local_source_path", None) or getattr(entry, "prepared_path", None)


def has_inferred_game_path(entry: object) -> bool:
    """True when ``entry`` maps to a game-relative virtual path rather than ``local/``."""

    raw = entry if isinstance(entry, str) else getattr(entry, "path", "")
    normalized = str(raw or "").replace("\\", "/").strip().lstrip("/").casefold()
    return bool(normalized) and not normalized.startswith(LOCAL_SYNTHETIC_PREFIX)


def _sha256_file(path: Path, *, max_bytes: int, stop_event: threading.Event | None = None) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as stream:
        while True:
            raise_if_cancelled(stop_event, "Loading local mesh was cancelled.")
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(
                    f"{path.name} exceeds the {max_bytes // (1024 * 1024)} MiB local file size limit."
                )
            digest.update(chunk)
    return digest.hexdigest(), total


def _strip_mod_container_prefix(relative: PurePosixPath) -> str:
    from cdmw.core.mod_package import normalize_mod_package_payload_path

    normalized = normalize_mod_package_payload_path(relative.as_posix()).as_posix().strip("/")
    parts = [part for part in PurePosixPath(normalized).parts if part and part != "."]
    if parts and parts[0].casefold() == "files":
        parts = parts[1:]
    if parts and parts[0].isdigit():
        parts = parts[1:]
    return "/".join(parts)


def infer_local_mesh_virtual_path(
    mesh_path: Path,
    *,
    mod_root: Path | None = None,
) -> tuple[str, Path | None, bool]:
    """Return ``(virtual_archive_path, inferred_mod_root, inferred_game_path)``."""

    resolved = Path(mesh_path).resolve()
    if mod_root is not None:
        resolved_root = Path(mod_root).resolve()
        try:
            rel = PurePosixPath(resolved.relative_to(resolved_root).as_posix())
        except ValueError:
            rel = None
        if rel is not None:
            stripped = _strip_mod_container_prefix(rel)
            if stripped and "/" in stripped:
                return stripped, resolved_root, True

    parts = resolved.parts
    for index in range(1, len(parts) - 1):
        segment = str(parts[index] or "").strip().casefold()
        prev_segment = str(parts[index - 1] or "").strip().casefold()
        if segment == "common" and prev_segment == "steamapps":
            continue
        if segment in _KNOWN_GAME_ROOT_DIRS:
            inferred_root = Path(*parts[:index])
            rel_posix = PurePosixPath(*parts[index:]).as_posix().strip("/")
            if rel_posix:
                return rel_posix, inferred_root, True

    return f"{LOCAL_SYNTHETIC_PREFIX}{resolved.name}", resolved.parent, False


def _expected_sidecar_virtual_path(virtual_path: str) -> str:
    normalized = str(virtual_path or "").replace("\\", "/").strip().strip("/")
    suffix = PurePosixPath(normalized).suffix.casefold()
    if suffix == ".pac":
        lowered = normalized.casefold()
        if "/model/" in lowered:
            at = lowered.index("/model/")
            return f"{normalized[:at]}/modelproperty/{normalized[at + len('/model/'):]}_xml"
        return f"{normalized}_xml"
    if suffix in {".pam", ".pamlod"}:
        return str(PurePosixPath(normalized).with_suffix(".pami"))
    return ""


def _local_entry_for_file(
    file_path: Path,
    virtual_path: str,
    *,
    note: str,
    max_bytes: int,
    stop_event: threading.Event | None = None,
) -> ArchiveEntry | None:
    if file_path.is_symlink() or not file_path.is_file():
        return None
    try:
        size = int(file_path.stat().st_size)
    except OSError:
        return None
    if size <= 0 or size > max_bytes:
        return None
    digest, exact_size = _sha256_file(file_path, max_bytes=max_bytes, stop_event=stop_event)
    return ArchiveEntry(
        path=virtual_path.replace("\\", "/").strip().strip("/"),
        pamt_path=file_path.parent,
        paz_file=file_path,
        offset=0,
        comp_size=exact_size,
        orig_size=exact_size,
        flags=0,
        paz_index=0,
        prepared_path=file_path,
        prepared_sha256=digest,
        prepared_note=note,
        prepared_size=exact_size,
    )


def _find_under_mod_root(mod_root: Path, virtual_path: str) -> Path | None:
    rel = PurePosixPath(str(virtual_path or "").replace("\\", "/").strip().strip("/"))
    if not rel.parts or ".." in rel.parts:
        return None
    resolved_root = mod_root.resolve()
    candidates = [
        mod_root.joinpath(*rel.parts),
        mod_root / "files" / Path(*rel.parts),
    ]
    for candidate in candidates:
        try:
            if candidate.is_symlink() or not candidate.is_file():
                continue
            if candidate.resolve().is_relative_to(resolved_root):
                return candidate.resolve()
        except OSError:
            continue
    return None


def _index_local_folder(
    root: Path,
    *,
    suffixes: tuple[str, ...],
    stop_event: threading.Event | None = None,
) -> tuple[dict[str, Path], dict[str, Path]]:
    by_rel: dict[str, Path] = {}
    by_name: dict[str, Path] = {}
    duplicate_names: set[str] = set()
    duplicate_paths: set[str] = set()

    def add_unique(index, duplicates, key, candidate):
        if key in duplicates:
            return
        if key in index:
            duplicates.add(key)
            del index[key]
        else:
            index[key] = candidate

    if not root.is_dir():
        return by_rel, by_name
    visited = 0
    for current, dirs, files in os.walk(root):
        raise_if_cancelled(stop_event, "Loading local mesh was cancelled.")
        dirs[:] = sorted(name for name in dirs if not name.startswith(".") and not (Path(current) / name).is_symlink())
        for name in sorted(files):
            visited += 1
            if visited > _MAX_SCAN_ENTRIES:
                return by_rel, by_name
            if not name.casefold().endswith(suffixes):
                continue
            candidate = Path(current) / name
            if candidate.is_symlink():
                continue
            try:
                rel = PurePosixPath(candidate.relative_to(root).as_posix())
            except ValueError:
                continue
            stripped = _strip_mod_container_prefix(rel)
            physical = candidate.resolve()
            if stripped:
                add_unique(by_rel, duplicate_paths, stripped.casefold(), physical)
            add_unique(by_name, duplicate_names, name.casefold(), physical)
    return by_rel, by_name


@dataclass(frozen=True, slots=True)
class LocalMeshPreparedSource:
    entry: ArchiveEntry
    local_entries: tuple[ArchiveEntry, ...]
    missing_vanilla_paths: tuple[str, ...]
    missing_vanilla_basenames: tuple[str, ...]
    source_path: Path
    inferred_game_path: bool
    mod_root: Path | None


def prepare_local_mesh_source(
    mesh_path: Path | str,
    *,
    mod_root: Path | str | None = None,
    stop_event: threading.Event | None = None,
) -> LocalMeshPreparedSource:
    """Validate and prepare a loose ``.pac``/``.pam``/``.pamlod`` and its local companions."""

    from cdmw.core.appearance_composite import _extract_dds_reference_paths
    from cdmw.modding.skeleton_parser import iter_pab_lookup_basenames

    raw_path = Path(mesh_path).expanduser()
    if raw_path.is_symlink():
        raise ValueError(f"Refusing symlinked mesh file: {raw_path.name}")
    if not raw_path.is_file():
        raise FileNotFoundError(f"Mesh file not found: {raw_path}")
    resolved = raw_path.resolve()
    suffix = resolved.suffix.casefold()
    if suffix not in ARCHIVE_MESH_EXTENSIONS:
        raise ValueError(f"Unsupported local mesh format '{suffix or '(none)'}'. Expected .pac, .pam, or .pamlod.")

    digest, size = _sha256_file(resolved, max_bytes=MAX_LOCAL_MESH_BYTES, stop_event=stop_event)
    explicit_root = Path(mod_root).expanduser().resolve() if mod_root is not None else None
    virtual_path, inferred_root, inferred_game_path = infer_local_mesh_virtual_path(
        resolved,
        mod_root=explicit_root,
    )
    note = f"{LOCAL_MESH_NOTE_PREFIX}: {resolved.name}"
    entry = ArchiveEntry(
        path=virtual_path,
        pamt_path=resolved.parent,
        paz_file=resolved,
        offset=0,
        comp_size=size,
        orig_size=size,
        flags=0,
        paz_index=0,
        prepared_path=resolved, local_source_path=resolved,
        prepared_sha256=digest,
        prepared_note=note,
        prepared_size=size,
    )

    entries: list[ArchiveEntry] = [entry]
    seen_paths: set[str] = {virtual_path.casefold()}
    total_dep_bytes = 0
    missing_paths: list[str] = []
    seen_missing: set[str] = set()

    def _add_local_entry(file_path: Path, dep_virtual_path: str) -> ArchiveEntry | None:
        nonlocal total_dep_bytes
        key = dep_virtual_path.replace("\\", "/").strip().strip("/").casefold()
        if not key or key in seen_paths or len(entries) >= MAX_LOCAL_DEPENDENCIES:
            return None
        remaining = MAX_LOCAL_DEPENDENCY_BYTES - total_dep_bytes
        if remaining <= 0:
            return None
        dep_entry = _local_entry_for_file(
            file_path,
            dep_virtual_path,
            note=note,
            max_bytes=min(MAX_LOCAL_MESH_BYTES, remaining),
            stop_event=stop_event,
        )
        if dep_entry is None:
            return None
        total_dep_bytes += int(dep_entry.prepared_size or 0)
        seen_paths.add(key)
        entries.append(dep_entry)
        return dep_entry

    def _add_missing_path(candidate_path: str) -> None:
        normalized = str(candidate_path or "").replace("\\", "/").strip().strip("/")
        key = normalized.casefold()
        if not key or key in seen_paths or key in seen_missing or len(missing_paths) >= MAX_LOCAL_DEPENDENCIES:
            return
        seen_missing.add(key)
        missing_paths.append(normalized)

    # 1. Resolve matching material sidecar (.pac_xml / .pami)
    sidecar_virtual = _expected_sidecar_virtual_path(virtual_path)
    sidecar_candidates: list[tuple[Path, str]] = []
    if inferred_game_path and inferred_root is not None and sidecar_virtual:
        direct_sidecar = _find_under_mod_root(inferred_root, sidecar_virtual)
        if direct_sidecar is not None:
            sidecar_candidates.append((direct_sidecar, sidecar_virtual))
    sibling_sidecar = (
        resolved.with_name(resolved.name + "_xml")
        if suffix == ".pac"
        else resolved.with_suffix(".pami")
    )
    if sibling_sidecar.is_file() and not sibling_sidecar.is_symlink():
        target_virtual = sidecar_virtual or f"{LOCAL_SYNTHETIC_PREFIX}{sibling_sidecar.name}"
        sidecar_candidates.append((sibling_sidecar.resolve(), target_virtual))

    sidecar_entries: list[ArchiveEntry] = []
    for sidecar_path, target_virtual in sidecar_candidates:
        added = _add_local_entry(sidecar_path, target_virtual)
        if added is not None:
            sidecar_entries.append(added)
            break
    if not sidecar_entries and inferred_game_path and sidecar_virtual:
        _add_missing_path(sidecar_virtual)

    # 2. Discover local .dds textures and .pab skeletons
    scan_root = inferred_root if inferred_game_path and inferred_root is not None else resolved.parent
    dds_by_rel, dds_by_name = _index_local_folder(scan_root, suffixes=(".dds",), stop_event=stop_event)
    pab_by_rel, pab_by_name = _index_local_folder(scan_root, suffixes=(".pab",), stop_event=stop_event)

    for sidecar_entry in sidecar_entries:
        if sidecar_entry.prepared_path is None:
            continue
        try:
            text = Path(sidecar_entry.prepared_path).read_text("utf-8", errors="ignore")
        except OSError:
            continue
        for ref in _extract_dds_reference_paths(text):
            raise_if_cancelled(stop_event, "Loading local mesh was cancelled.")
            ref_norm = str(ref or "").replace("\\", "/").strip().strip("/")
            if not ref_norm:
                continue
            ref_key = ref_norm.casefold()
            local_dds = dds_by_rel.get(ref_key) or dds_by_name.get(PurePosixPath(ref_norm).name.casefold())
            if local_dds is not None:
                _add_local_entry(local_dds, ref_norm)
            else:
                _add_missing_path(ref_norm)

    # Include any sibling .dds textures in the same directory when no sidecar listed them
    for sibling in sorted(resolved.parent.iterdir()):
        if len(entries) >= MAX_LOCAL_DEPENDENCIES:
            break
        if sibling.is_symlink() or not sibling.is_file():
            continue
        if sibling.suffix.casefold() == ".dds":
            rel_virtual = (
                _strip_mod_container_prefix(PurePosixPath(sibling.relative_to(scan_root).as_posix()))
                if scan_root != resolved.parent and sibling.resolve().is_relative_to(scan_root.resolve())
                else f"{LOCAL_SYNTHETIC_PREFIX}{sibling.name}"
            )
            _add_local_entry(sibling.resolve(), rel_virtual or f"{LOCAL_SYNTHETIC_PREFIX}{sibling.name}")

    missing_basenames: list[str] = []
    if suffix == ".pac":
        candidate_pabs = iter_pab_lookup_basenames(virtual_path)
        found_local_pab = False
        for pab_name in candidate_pabs:
            local_pab = pab_by_name.get(pab_name.casefold())
            if local_pab is not None:
                pab_virtual = next(
                    (rel_key for rel_key, rel_path in pab_by_rel.items() if rel_path == local_pab),
                    f"{LOCAL_SYNTHETIC_PREFIX}{local_pab.name}",
                )
                if _add_local_entry(local_pab, pab_virtual) is not None:
                    found_local_pab = True
        if not found_local_pab:
            for pab_rel, pab_path in sorted(pab_by_rel.items())[:8]:
                if pab_path.name.casefold() not in pab_by_name:
                    continue
                if _add_local_entry(pab_path, pab_rel) is not None:
                    found_local_pab = True
        if not found_local_pab:
            missing_basenames.extend(candidate_pabs[:24])

    return LocalMeshPreparedSource(
        entry=entry,
        local_entries=tuple(entries),
        missing_vanilla_paths=tuple(missing_paths),
        missing_vanilla_basenames=tuple(missing_basenames),
        source_path=resolved,
        inferred_game_path=inferred_game_path,
        mod_root=inferred_root,
    )


__all__ = [
    "LOCAL_MESH_NOTE_PREFIX",
    "LOCAL_SYNTHETIC_PREFIX",
    "LocalMeshPreparedSource",
    "MAX_LOCAL_DEPENDENCIES",
    "MAX_LOCAL_DEPENDENCY_BYTES",
    "MAX_LOCAL_MESH_BYTES",
    "has_inferred_game_path",
    "infer_local_mesh_virtual_path",
    "is_local_mesh_entry",
    "prepare_local_mesh_source",
]
