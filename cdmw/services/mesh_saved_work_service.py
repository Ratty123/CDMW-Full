"""Saved Mesh Editor drafts and built mods: records, baselines and the list.

A draft is a Mesh Editor layer project inside a workspace folder under the
draft root, described by a ``modify_original_workspace.json`` manifest. Drafts
made by an archive session carry a copy of the mesh they started from, so a
later edit pass can be resumed after the in-session result has gone.

Built mods are listed in one index beside the drafts, and the item packages
Create New Item writes in another (``item_package_saved_work``). A mod built from a
session with a draft keeps a frozen copy of that draft, so continuing it
restores the state it was built from. Drafts and built mods can carry a
name, notes and a user project from ``projects.json``. This module never
writes to game archives and never deletes a mod folder.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from uuid import uuid4

from cdmw.core.filesystem import filesystem_path, resolve_logical_path
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.models import ArchiveEntry
from cdmw.services.atomic_file_service import atomic_write_text

WORKSPACE_MANIFEST_NAME = "modify_original_workspace.json"
WORKSPACE_MANIFEST_FORMAT = "cdmw_modify_original_workspace_v1"
#: A draft's machine-local caches (``mesh_pbr_paint_edit.LOCAL_DIRNAME``): never copied.
LOCAL_CACHE_DIRNAME = ".cdmw-local"
DRAFT_ORIGIN = "mesh_editor_session"
DRAFT_MODE = "persistent_app_draft"
BUILT_MOD_DRAFT_MODE = "built_mod_draft"
PROJECT_RELATIVE_PATH = "mesh_layers/mesh_layer_project.json"
BASELINE_DIRNAME = "baseline"
BUILT_MODS_INDEX_NAME = "built_mods.json"
BUILT_MODS_INDEX_FORMAT = "cdmw_mesh_editor_built_mods_v1"
PROJECTS_INDEX_NAME = "projects.json"
PROJECTS_INDEX_FORMAT = "cdmw_mesh_editor_projects_v1"
MAX_NAME_LENGTH = 120
MAX_NOTES_LENGTH = 4000
KIND_DRAFT = "draft"
KIND_BUILT_MOD = "built_mod"
KIND_ITEM_PACKAGE = "item_package"
MAX_LISTED_ROWS = 2000
MAX_BASELINE_BYTES = 1024 * 1024 * 1024
_MESH_SUFFIXES = (".pac", ".pam", ".pamlod")
# Serializes every read-modify-write of saved-work JSON, including the
# autosave's manifest update, so a rename cannot be lost to a concurrent save.
SAVED_WORK_LOCK = threading.RLock()
_INDEX_LOCK = SAVED_WORK_LOCK

STATUS_CHECKING = "checking"
STATUS_MATCHES = "matches"
STATUS_GAME_UPDATED = "game_updated"
STATUS_SOURCE_MISSING = "source_missing"
STATUS_MOD_MISSING = "mod_missing"
STATUS_ORIGINAL_UNKNOWN = "original_unknown"
STATUS_GAME_NOT_LOADED = "game_not_loaded"
STATUS_LOCAL_ONLY = "local_only"
STATUS_PACKAGE_FOUND = "package_found"
STATUS_PACKAGE_MISSING = "package_missing"


@dataclass(frozen=True, slots=True)
class MeshDraftRequest:
    """How the next archive session should save, and what it continues."""

    edit_pass: int = 1
    display_name: str = ""
    game_source_sha256: str = ""
    resume_manifest_path: Path | None = None
    seed_project_path: Path | None = None
    baseline_entries: tuple[ArchiveEntry, ...] = ()
    project_id: str = ""
    #: Every game file the session edits, primary first; empty for one file.
    target_paths: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class MeshDraftPlan:
    """A draft workspace that is created by the session's first save."""

    workspace_dir: Path
    manifest_path: Path
    project_path: Path
    manifest: Mapping[str, object]
    baseline_entries: tuple[ArchiveEntry, ...] = ()


@dataclass(frozen=True, slots=True)
class SavedWorkRow:
    kind: str
    row_id: str
    display_name: str
    saved_at: float
    source_archive_path: str
    source_package: str
    edit_pass: int
    folder: Path
    manifest_path: Path | None
    source_sha256: str
    game_source_sha256: str
    has_draft: bool
    mod_root: Path | None = None
    project_id: str = ""
    notes: str = ""
    #: The .cdmw file of an item package row; its draft, when kept, is ``manifest_path``.
    package_path: Path | None = None
    #: Every game file the draft or mod edits, primary first. Older records
    #: hold only ``source_archive_path``; read ``game_files`` for either.
    target_paths: tuple[str, ...] = ()

    @property
    def game_files(self) -> tuple[str, ...]:
        """Every game file of the row; the single source path for older records."""

        if self.is_built_mod and self.target_paths:
            return self.target_paths
        return target_paths_from_record({"target_paths": list(self.target_paths),
                                         "source_archive_path": self.source_archive_path})

    def for_continuation(self) -> SavedWorkRow:
        """A frozen draft reopens its source. A loose build needs an actual emitted mesh."""
        if not self.is_built_mod or self.manifest_path is not None:
            return self
        meshes = [path for path in self.game_files if path.casefold().endswith(_MESH_SUFFIXES)]
        if not meshes or self.source_archive_path.casefold() in {path.casefold() for path in meshes}:
            return self
        # The recorded hashes belong to the opening file, not to this other piece.
        return replace(self, source_archive_path=meshes[0], source_sha256="", game_source_sha256="")

    @property
    def is_built_mod(self) -> bool:
        return self.kind == KIND_BUILT_MOD

    @property
    def is_item_package(self) -> bool:
        return self.kind == KIND_ITEM_PACKAGE


@dataclass(frozen=True, slots=True)
class SavedWorkProject:
    """A user's own grouping of drafts and built mods."""

    project_id: str
    name: str
    created_at: float = 0.0


def clean_name(value: object) -> str:
    """One line of text, as a name shown in the list."""

    return " ".join(str(value or "").split())[:MAX_NAME_LENGTH]


def clean_notes(value: object) -> str:
    return str(value or "").replace("\r\n", "\n").strip()[:MAX_NOTES_LENGTH]


def _clean_game_path(value: object) -> str:
    return str(value or "").replace("\\", "/").strip().strip("/")


def target_paths_from_record(record: Mapping[str, object] | None) -> tuple[str, ...]:
    """Every game file a draft or built mod record names, primary first, without repeats.

    Records written before multi-file sessions have only ``source_archive_path``.
    """

    if not record:
        return ()
    raw = record.get("target_paths")
    values = [] if record.get("targets_complete") and raw else [_clean_game_path(record.get("source_archive_path"))]
    if isinstance(raw, (list, tuple)):
        values.extend(_clean_game_path(value) for value in raw)
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value and value.casefold() not in seen:
            seen.add(value.casefold())
            result.append(value)
    return tuple(result)


def _clean_sha(value: object) -> str:
    text = str(value or "").strip().lower()
    return text if len(text) == 64 and all(char in "0123456789abcdef" for char in text) else ""


def _positive_int(value: object, default: int = 0) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return parsed if parsed > 0 else default


def _float(value: object, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _read_json(path: Path) -> Mapping[str, object] | None:
    try:
        payload = json.loads(filesystem_path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, Mapping) else None


def _sha256_file(path: Path, stop_event: threading.Event | None = None) -> str:
    digest = hashlib.sha256()
    with filesystem_path(path).open("rb") as handle:
        while block := handle.read(1024 * 1024):
            raise_if_cancelled(stop_event, "Saved work was cancelled.")
            digest.update(block)
    return digest.hexdigest()


def _slug(text: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9_-]+", "-", str(text or "")).strip("-").lower()
    return stem[:40] or "mesh"


def default_display_name(archive_path: str) -> str:
    return PurePosixPath(str(archive_path or "").replace("\\", "/")).stem or "mesh"


def entry_record(entry: ArchiveEntry) -> dict[str, object]:
    """JSON fields that rebuild an archive location without its prepared copy."""
    from cdmw.services.mesh_refit_body_sources import is_reference_body_entry

    return {
        "path": str(entry.path),
        "pamt_path": str(entry.pamt_path),
        "paz_file": str(entry.paz_file),
        "offset": int(entry.offset),
        "comp_size": int(entry.comp_size),
        "orig_size": int(entry.orig_size),
        "flags": int(entry.flags),
        "paz_index": int(entry.paz_index),
        **({"local_source_path": str(entry.local_source_path)} if entry.local_source_path else {}),
        **({"reference_only": True} if is_reference_body_entry(entry) else {}),
    }


def entry_from_record(record: Mapping[str, object]) -> ArchiveEntry:
    original = Path(record["local_source_path"]) if record.get("local_source_path") else None
    if original is None:
        # Legacy local entries used the model file itself as the data path
        # and its parent as the package location. Real archives use a PAMT.
        file = Path(str(record.get("paz_file") or ""))
        if (file.is_absolute() and file.suffix.casefold() in _MESH_SUFFIXES
                and file.parent == Path(str(record.get("pamt_path") or ""))):
            original = file
    return ArchiveEntry(
        path=str(record.get("path") or ""),
        pamt_path=Path(str(record.get("pamt_path") or "")),
        paz_file=Path(str(record.get("paz_file") or "")),
        offset=int(record.get("offset") or 0),
        comp_size=int(record.get("comp_size") or 0),
        orig_size=int(record.get("orig_size") or 0),
        flags=int(record.get("flags") or 0),
        paz_index=int(record.get("paz_index") or 0),
        local_source_path=original,
        reference_only=bool(record.get("reference_only")),
    )


def _inside(root: Path, candidate: Path) -> bool:
    root = resolve_logical_path(root)
    resolved = resolve_logical_path(candidate)
    return resolved != root and root in resolved.parents


# ---------------------------------------------------------------- draft plans


def plan_session_draft(
    draft_root: Path | str,
    entry: ArchiveEntry,
    *,
    source_sha256: str,
    request: MeshDraftRequest | None = None,
    now: float | None = None,
) -> MeshDraftPlan:
    """Name a new draft folder; nothing is written until the first save."""

    request = request or MeshDraftRequest()
    source_hash = _clean_sha(source_sha256)
    if not source_hash:
        raise ValueError("A Mesh Editor draft needs the exact SHA-256 of its source mesh.")
    root = resolve_logical_path(draft_root)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now if now is not None else time.time()))
    workspace = root / f"{_slug(default_display_name(entry.path))}-{stamp}-{uuid4().hex[:6]}"
    created = float(now if now is not None else time.time())
    manifest = {
        "format": WORKSPACE_MANIFEST_FORMAT,
        "draft_origin": DRAFT_ORIGIN,
        "workspace_mode": DRAFT_MODE,
        "display_name": str(request.display_name or default_display_name(entry.path)),
        "source_archive_path": str(entry.path),
        "source_package": entry.package_label,
        "source_entry": entry_record(entry),
        "source_asset_sha256": source_hash,
        "game_source_sha256": _clean_sha(request.game_source_sha256) or (
            source_hash if int(request.edit_pass) <= 1 else ""
        ),
        "edit_pass": max(1, int(request.edit_pass or 1)),
        "editable_obj": "",
        "mesh_layer_project": PROJECT_RELATIVE_PATH,
        "project_id": str(request.project_id or ""),
        "notes": "",
        "target_paths": list(target_paths_from_record({"source_archive_path": str(entry.path),
                                                       "target_paths": list(request.target_paths)})),
        "created_at": created,
        "updated_at": created,
    }
    return MeshDraftPlan(
        workspace_dir=workspace,
        manifest_path=workspace / WORKSPACE_MANIFEST_NAME,
        project_path=workspace / PROJECT_RELATIVE_PATH,
        manifest=manifest,
        baseline_entries=tuple(request.baseline_entries),
    )


def ensure_session_draft_workspace(
    plan: MeshDraftPlan,
    source_data: bytes,
    *,
    stop_event: threading.Event | None = None,
) -> Path:
    """Create the planned draft folder with its baseline copies, once."""

    manifest_path = Path(plan.manifest_path)
    if filesystem_path(manifest_path).is_file():
        return manifest_path
    data = bytes(source_data or b"")
    if hashlib.sha256(data).hexdigest() != plan.manifest.get("source_asset_sha256"):
        raise ValueError("The draft's source mesh changed before it could be saved.")
    workspace = Path(plan.workspace_dir)
    baseline = workspace / BASELINE_DIRNAME
    filesystem_path(baseline).mkdir(parents=True, exist_ok=True)
    source_name = PurePosixPath(str(plan.manifest.get("source_archive_path") or "source")).name or "source"
    mesh_file = baseline / f"00000-{source_name}"
    filesystem_path(mesh_file).write_bytes(data)
    total = len(data)
    files: list[dict[str, object]] = []
    for index, entry in enumerate(plan.baseline_entries, start=1):
        raise_if_cancelled(stop_event, "Mesh layer autosave cancelled.")
        if entry.prepared_path is None:
            continue
        source = Path(entry.prepared_path)
        size = filesystem_path(source).stat().st_size
        total += size
        if total > MAX_BASELINE_BYTES:
            raise ValueError("The draft's edited source files exceed the 1 GiB limit.")
        target = baseline / f"{index:05d}-{entry.basename}"
        shutil.copyfile(filesystem_path(source), filesystem_path(target))
        digest = _sha256_file(target, stop_event)
        if entry.prepared_sha256 and digest != entry.prepared_sha256.casefold():
            raise ValueError(f"An edited source file changed while saving the draft: {entry.path}")
        files.append({**entry_record(entry), "file": target.relative_to(workspace).as_posix(),
                      "sha256": digest, "size": size, "note": entry.prepared_note})
    raise_if_cancelled(stop_event, "Mesh layer autosave cancelled.")
    with SAVED_WORK_LOCK:
        manifest = dict(plan.manifest)
        manifest["baseline"] = {
            "mesh": mesh_file.relative_to(workspace).as_posix(),
            "mesh_sha256": manifest["source_asset_sha256"],
            "mesh_size": len(data),
            "files": files,
        }
        manifest["updated_at"] = time.time()
        atomic_write_text(manifest_path, json.dumps(manifest, indent=2, sort_keys=True))
    return manifest_path


def read_draft_manifest(manifest_path: Path | str) -> Mapping[str, object] | None:
    payload = _read_json(Path(manifest_path))
    if payload is None or payload.get("format") != WORKSPACE_MANIFEST_FORMAT:
        return None
    return payload


def draft_lineage(manifest: Mapping[str, object] | None) -> dict[str, object]:
    """Fields a later edit pass inherits from the draft it continues."""

    if not manifest:
        return {}
    return {
        "display_name": str(manifest.get("display_name") or ""),
        "edit_pass": max(1, _positive_int(manifest.get("edit_pass"), 1)),
        "game_source_sha256": _clean_sha(manifest.get("game_source_sha256")),
        "project_id": str(manifest.get("project_id") or ""),
    }


def name_session_draft(
    manifest_path: Path | str | None,
    plan: MeshDraftPlan | None,
    *,
    name: str,
    project_id: str | None = None,
) -> None:
    """Name the draft an open session writes, before or after its first save."""

    cleaned = clean_name(name)
    if not cleaned:
        raise ValueError("Enter a name.")
    updates: dict[str, object] = {"display_name": cleaned}
    if project_id is not None:
        updates["project_id"] = str(project_id)
    with SAVED_WORK_LOCK:
        manifest = read_draft_manifest(manifest_path) if manifest_path is not None else None
        if manifest is not None:
            atomic_write_text(Path(manifest_path), json.dumps({**dict(manifest), **updates}, indent=2, sort_keys=True))
            return
        if plan is None:
            raise ValueError("This mesh has no draft yet.")
        # The planned manifest is written by the session's first save.
        plan.manifest.update(updates)


def draft_baseline_entries(
    manifest_path: Path | str,
    live_entry: ArchiveEntry | None = None,
    *,
    edited_note: str,
) -> tuple[ArchiveEntry, tuple[ArchiveEntry, ...]]:
    """Rebuild prepared archive entries from a draft's saved source copies.

    ``live_entry`` supplies the current archive location of the mesh. The saved
    location is used when the game no longer lists the file.
    """

    manifest_file = Path(manifest_path).resolve()
    manifest = read_draft_manifest(manifest_file)
    baseline = manifest.get("baseline") if manifest else None
    if not isinstance(baseline, Mapping):
        raise ValueError("This draft has no saved copy of its source mesh.")
    workspace = manifest_file.parent

    def saved_file(relative: object, expected_sha: object) -> tuple[Path, str, int]:
        path = (workspace / str(relative or "")).resolve()
        if not _inside(workspace, path) or not filesystem_path(path).is_file():
            raise ValueError("A saved source file of this draft is missing.")
        digest = _sha256_file(path)
        if digest != _clean_sha(expected_sha):
            raise ValueError("A saved source file of this draft has been changed.")
        return path, digest, filesystem_path(path).stat().st_size

    mesh_path, mesh_sha, mesh_size = saved_file(baseline.get("mesh"), baseline.get("mesh_sha256"))
    record = manifest.get("source_entry")
    base_entry = live_entry if live_entry is not None else (
        entry_from_record(record) if isinstance(record, Mapping) else None)
    if base_entry is None:
        raise ValueError("This draft does not record its game file location.")
    if isinstance(record, Mapping):
        saved_origin = entry_from_record(record)
        base_entry = replace(base_entry, local_source_path=saved_origin.local_source_path or base_entry.local_source_path,
                             reference_only=base_entry.reference_only or saved_origin.reference_only)
    # A later pass over a material-only mod still starts from the game's own mesh.
    mesh_note = edited_note if (_positive_int(manifest.get("edit_pass"), 1) > 1
                                and mesh_sha != _clean_sha(manifest.get("game_source_sha256"))) else ""
    mesh_entry = replace(base_entry, prepared_path=mesh_path, prepared_sha256=mesh_sha,
                         prepared_size=mesh_size, prepared_note=mesh_note,
                         content_analysis_json_path=None, content_analysis_text_path=None,
                         content_analysis_version="")
    companions: list[ArchiveEntry] = []
    for item in baseline.get("files") or ():
        if not isinstance(item, Mapping):
            continue
        path, digest, size = saved_file(item.get("file"), item.get("sha256"))
        companions.append(replace(entry_from_record(item), prepared_path=path, prepared_sha256=digest,
                                  prepared_size=size, prepared_note=str(item.get("note") or edited_note)))
    return mesh_entry, tuple(companions)


# ------------------------------------------------------------------ the list


def _draft_row(workspace: Path) -> SavedWorkRow | None:
    manifest_path = workspace / WORKSPACE_MANIFEST_NAME
    manifest = read_draft_manifest(manifest_path)
    if manifest is None or str(manifest.get("workspace_mode") or "") != DRAFT_MODE:
        return None
    raw_project = str(manifest.get("mesh_layer_project") or PROJECT_RELATIVE_PATH)
    project = Path(raw_project)
    if not project.is_absolute():
        project = workspace / project
    if not filesystem_path(project).is_file():
        # A draft whose first Mesh Editor session never finished, as after a
        # crash, still has its unfinished edits to continue from (P14).
        from cdmw.services.mesh_history_journal import read_editor_recovery

        if read_editor_recovery(project.parent) is None:
            return None
    source_hash = _clean_sha(manifest.get("source_asset_sha256"))
    if not source_hash:
        return None
    source_path = str(manifest.get("source_archive_path") or "")
    return SavedWorkRow(
        kind=KIND_DRAFT,
        row_id=workspace.name,
        display_name=str(manifest.get("display_name") or "") or default_display_name(source_path) or workspace.name,
        saved_at=_float(manifest.get("updated_at", manifest.get("created_at")), 0.0),
        source_archive_path=source_path,
        source_package=str(manifest.get("source_package") or ""),
        edit_pass=max(1, _positive_int(manifest.get("edit_pass"), 1)),
        folder=workspace,
        manifest_path=manifest_path.resolve(),
        source_sha256=source_hash,
        game_source_sha256=_clean_sha(manifest.get("game_source_sha256")),
        has_draft=True,
        project_id=str(manifest.get("project_id") or ""),
        notes=str(manifest.get("notes") or ""),
        target_paths=target_paths_from_record(manifest),
    )


def built_mods_index_path(draft_root: Path | str) -> Path:
    return Path(draft_root).expanduser().resolve() / BUILT_MODS_INDEX_NAME


def _read_index(draft_root: Path | str) -> list[dict[str, object]]:
    payload = _read_json(built_mods_index_path(draft_root))
    if payload is None or payload.get("format") != BUILT_MODS_INDEX_FORMAT:
        return []
    return [dict(item) for item in payload.get("mods") or () if isinstance(item, Mapping)]


def _write_index(draft_root: Path | str, records: Sequence[Mapping[str, object]]) -> None:
    path = built_mods_index_path(draft_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps({"format": BUILT_MODS_INDEX_FORMAT, "mods": list(records)},
                                       indent=2, sort_keys=True))


def _built_mod_row(draft_root: Path, record: Mapping[str, object]) -> SavedWorkRow | None:
    record_id = str(record.get("id") or "")
    raw_root = str(record.get("mod_root") or "")
    if not record_id or not raw_root:
        return None
    manifest_path = None
    raw_draft = str(record.get("draft_dir") or "")
    if raw_draft:
        candidate = (draft_root / raw_draft).resolve()
        if _inside(draft_root, candidate) and filesystem_path(candidate / WORKSPACE_MANIFEST_NAME).is_file():
            manifest_path = candidate / WORKSPACE_MANIFEST_NAME
    mod_root = Path(raw_root)
    return SavedWorkRow(
        kind=KIND_BUILT_MOD,
        row_id=record_id,
        display_name=str(record.get("display_name") or mod_root.name),
        saved_at=_float(record.get("built_at"), 0.0),
        source_archive_path=str(record.get("source_archive_path") or ""),
        source_package=str(record.get("source_package") or ""),
        edit_pass=_positive_int(record.get("edit_pass"), 0),
        folder=mod_root,
        manifest_path=manifest_path,
        source_sha256=_clean_sha(record.get("source_sha256")),
        game_source_sha256=_clean_sha(record.get("game_source_sha256")),
        has_draft=manifest_path is not None,
        mod_root=mod_root,
        project_id=str(record.get("project_id") or ""),
        notes=str(record.get("notes") or ""),
        target_paths=target_paths_from_record(record),
    )


def _item_package_row(draft_root: Path, record: Mapping[str, object]) -> SavedWorkRow:
    from cdmw.services.item_package_saved_work import item_package_draft_path

    package = Path(str(record.get("package_path") or ""))
    draft = item_package_draft_path(draft_root, record)
    return SavedWorkRow(
        kind=KIND_ITEM_PACKAGE,
        row_id=str(record.get("id") or ""),
        display_name=str(record.get("display_name") or package.stem),
        saved_at=_float(record.get("built_at"), 0.0),
        source_archive_path="",
        source_package=str(record.get("template_name") or ""),
        edit_pass=_positive_int(record.get("revision"), 0),
        folder=package.parent,
        manifest_path=draft,
        source_sha256="",
        game_source_sha256="",
        has_draft=draft is not None,
        project_id=str(record.get("project_id") or ""),
        notes=str(record.get("notes") or ""),
        package_path=package,
    )


def list_saved_work(draft_root: Path | str, *, path_filter: str = "") -> tuple[SavedWorkRow, ...]:
    """Every draft, indexed built mod and item package, newest first. Reads small JSON only."""

    from cdmw.services.item_package_saved_work import MAX_LISTED_PACKAGES, read_item_package_index

    root = Path(draft_root).expanduser().resolve()
    rows: list[SavedWorkRow] = []
    if root.is_dir():
        for workspace in sorted(root.iterdir()):
            if len(rows) >= MAX_LISTED_ROWS:
                break
            if workspace.is_dir():
                row = _draft_row(workspace)
                if row is not None:
                    rows.append(row)
    for record in _read_index(root)[:MAX_LISTED_ROWS]:
        row = _built_mod_row(root, record)
        if row is not None:
            rows.append(row)
    rows.extend(_item_package_row(root, record) for record in read_item_package_index(root)[:MAX_LISTED_PACKAGES])
    wanted = str(path_filter or "").replace("\\", "/").strip().strip("/").casefold()
    if wanted:
        rows = [row for row in rows if any(path.casefold() == wanted for path in row.game_files)]
    return tuple(sorted(rows, key=lambda row: row.saved_at, reverse=True))


def saved_work_status(
    row: SavedWorkRow,
    *,
    found: bool,
    current_sha256: str = "",
    local_file_exists: bool = False,
) -> str:
    """Compare a row's original game file with the current game file."""

    if row.is_item_package:
        # A package pins its game files itself; Apply and Send to DMM check them.
        found_package = row.package_path is not None and filesystem_path(row.package_path).is_file()
        return STATUS_PACKAGE_FOUND if found_package else STATUS_PACKAGE_MISSING
    if row.is_built_mod and (row.mod_root is None or not row.mod_root.is_dir()):
        return STATUS_MOD_MISSING
    if not found:
        if row.is_built_mod and row.manifest_path is None and local_file_exists:  # in the mod itself
            return STATUS_LOCAL_ONLY
        return STATUS_SOURCE_MISSING
    current = _clean_sha(current_sha256)
    original = row.game_source_sha256 or (row.source_sha256 if row.edit_pass == 1 else "")
    if original:
        return STATUS_MATCHES if current == original else STATUS_GAME_UPDATED
    # A mod listed by hand may come from a later edit pass, so only a match
    # with its recorded source proves anything about the game file.
    return STATUS_MATCHES if current and current == row.source_sha256 else STATUS_ORIGINAL_UNKNOWN


def update_saved_work_details(
    draft_root: Path | str,
    row: SavedWorkRow,
    *,
    name: str | None = None,
    notes: str | None = None,
    project_id: str | None = None,
) -> None:
    """Change a row's name, notes or project. Folders keep their names."""

    updates: dict[str, object] = {}
    if name is not None:
        updates["display_name"] = clean_name(name)
        if not updates["display_name"]:
            raise ValueError("Enter a name.")
    if notes is not None:
        updates["notes"] = clean_notes(notes)
    if project_id is not None:
        updates["project_id"] = str(project_id)
    if not updates:
        return
    root = Path(draft_root).expanduser().resolve()
    if row.is_item_package:
        from cdmw.services.item_package_saved_work import update_item_package_details

        update_item_package_details(root, row.row_id, updates)
        return
    with SAVED_WORK_LOCK:
        if row.is_built_mod:
            records = _read_index(root)
            for record in records:
                if str(record.get("id") or "") == row.row_id:
                    record.update(updates)
                    break
            else:
                raise ValueError("This built mod is no longer in the list.")
            _write_index(root, records)
            return
        manifest_path = Path(row.manifest_path or "")
        if not _inside(root, manifest_path.parent):
            raise ValueError("This draft is not in CDMW's draft folder.")
        manifest = read_draft_manifest(manifest_path)
        if manifest is None:
            raise ValueError("This draft can no longer be read.")
        atomic_write_text(manifest_path, json.dumps({**dict(manifest), **updates}, indent=2, sort_keys=True))


def rename_saved_work(draft_root: Path | str, row: SavedWorkRow, new_name: str) -> None:
    """Change the name shown in the list. Folders keep their names."""

    update_saved_work_details(draft_root, row, name=new_name)


def assign_project(draft_root: Path | str, rows: Sequence[SavedWorkRow], project_id: str) -> None:
    """Put drafts and built mods into a project, or into none with ``""``."""

    project = str(project_id or "")
    if project and project not in {item.project_id for item in list_projects(draft_root)}:
        raise ValueError("This project no longer exists.")
    for row in rows:
        update_saved_work_details(draft_root, row, project_id=project)


def projects_index_path(draft_root: Path | str) -> Path:
    return Path(draft_root).expanduser().resolve() / PROJECTS_INDEX_NAME


def _read_projects(draft_root: Path | str) -> list[dict[str, object]]:
    payload = _read_json(projects_index_path(draft_root))
    if payload is None or payload.get("format") != PROJECTS_INDEX_FORMAT:
        return []
    return [dict(item) for item in payload.get("projects") or ()
            if isinstance(item, Mapping) and str(item.get("id") or "")]


def _write_projects(draft_root: Path | str, records: Sequence[Mapping[str, object]]) -> None:
    path = projects_index_path(draft_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps({"format": PROJECTS_INDEX_FORMAT, "projects": list(records)},
                                       indent=2, sort_keys=True))


def list_projects(draft_root: Path | str) -> tuple[SavedWorkProject, ...]:
    projects = [SavedWorkProject(str(item["id"]), clean_name(item.get("name")) or "Project",
                                 _float(item.get("created_at"), 0.0))
                for item in _read_projects(draft_root)]
    return tuple(sorted(projects, key=lambda project: project.name.casefold()))


def _require_unique_project_name(records: Sequence[Mapping[str, object]], name: str, skip: str = "") -> None:
    if any(str(item.get("id")) != skip and clean_name(item.get("name")).casefold() == name.casefold()
           for item in records):
        raise ValueError("A folder with this name already exists.")


def create_project(draft_root: Path | str, name: str) -> SavedWorkProject:
    cleaned = clean_name(name)
    if not cleaned:
        raise ValueError("Enter a name.")
    with SAVED_WORK_LOCK:
        records = _read_projects(draft_root)
        _require_unique_project_name(records, cleaned)
        project = SavedWorkProject(uuid4().hex, cleaned, time.time())
        records.append({"id": project.project_id, "name": project.name, "created_at": project.created_at})
        _write_projects(draft_root, records)
    return project


def rename_project(draft_root: Path | str, project_id: str, name: str) -> None:
    cleaned = clean_name(name)
    if not cleaned:
        raise ValueError("Enter a name.")
    with SAVED_WORK_LOCK:
        records = _read_projects(draft_root)
        _require_unique_project_name(records, cleaned, skip=str(project_id))
        for record in records:
            if str(record.get("id")) == str(project_id):
                record["name"] = cleaned
                break
        else:
            raise ValueError("This project no longer exists.")
        _write_projects(draft_root, records)


def delete_project(draft_root: Path | str, project_id: str) -> None:
    """Remove a project. Its drafts and built mods stay, with no project."""

    project = str(project_id or "")
    root = Path(draft_root).expanduser().resolve()
    with SAVED_WORK_LOCK:
        records = _read_projects(root)
        kept = [record for record in records if str(record.get("id")) != project]
        if len(kept) == len(records):
            raise ValueError("This project no longer exists.")
        for row in list_saved_work(root):
            if row.project_id == project:
                update_saved_work_details(root, row, project_id="")
        _write_projects(root, kept)


def duplicate_saved_draft(draft_root: Path | str, row: SavedWorkRow, name: str) -> Path:
    """Copy a draft into a new one with its own name, to try a variation."""

    if row.is_built_mod or row.is_item_package or row.manifest_path is None:
        raise ValueError("Only drafts can be duplicated.")
    cleaned = clean_name(name)
    if not cleaned:
        raise ValueError("Enter a name.")
    root = Path(draft_root).expanduser().resolve()
    source = Path(row.manifest_path).resolve().parent
    if not _inside(root, source):
        raise ValueError("This draft is not in CDMW's draft folder.")
    manifest = read_draft_manifest(source / WORKSPACE_MANIFEST_NAME)
    if manifest is None:
        raise ValueError("This draft can no longer be read.")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = root / f"{_slug(cleaned)}-{stamp}-{uuid4().hex[:6]}"
    try:
        _copy_draft(source, target, None)
        now = time.time()
        atomic_write_text(target / WORKSPACE_MANIFEST_NAME, json.dumps({
            **dict(manifest), "display_name": cleaned, "created_at": now, "updated_at": now,
            "mesh_layer_project": PROJECT_RELATIVE_PATH}, indent=2, sort_keys=True))
    except BaseException:
        shutil.rmtree(filesystem_path(target), ignore_errors=True)
        raise
    return target / WORKSPACE_MANIFEST_NAME


def _remove_owned_draft(root: Path, workspace: Path) -> None:
    root = resolve_logical_path(root)
    workspace = resolve_logical_path(workspace)
    if not _inside(root, workspace) or workspace.parent != root:
        raise ValueError("This draft is not in CDMW's draft folder.")
    if read_draft_manifest(workspace / WORKSPACE_MANIFEST_NAME) is None:
        raise ValueError("This folder is not a Mesh Editor draft.")
    shutil.rmtree(filesystem_path(workspace))


def delete_saved_draft(draft_root: Path | str, row: SavedWorkRow) -> None:
    if row.is_built_mod or row.is_item_package:
        raise ValueError("Built mods are removed from the list, never deleted here.")
    _remove_owned_draft(resolve_logical_path(draft_root), row.folder)


def remove_built_mod_from_list(draft_root: Path | str, row: SavedWorkRow) -> None:
    """Forget a built mod or item package and its saved editing state. Its files are kept."""

    if row.is_item_package:
        from cdmw.services.item_package_saved_work import remove_item_package_from_list

        remove_item_package_from_list(draft_root, row.row_id)
        return
    if not row.is_built_mod:
        raise ValueError("Only built mods can be removed from the list.")
    root = Path(draft_root).expanduser().resolve()
    with _INDEX_LOCK:
        records = _read_index(root)
        kept = [record for record in records if str(record.get("id") or "") != row.row_id]
        _write_index(root, kept)
    if row.manifest_path is not None:
        _remove_owned_draft(root, Path(row.manifest_path).parent)


# ------------------------------------------------------------- built mods


def _copy_draft(source_workspace: Path, target_workspace: Path, stop_event) -> None:
    """Copy a draft with its baseline and newest generations only."""

    from cdmw.services.mesh_pbr_paint_output import PBR_DRAFT_LOCK
    with PBR_DRAFT_LOCK:
        _copy_committed_draft(source_workspace, target_workspace, stop_event)


def _copy_committed_draft(source_workspace: Path, target_workspace: Path, stop_event) -> None:
    source_workspace = Path(source_workspace)
    io_source = filesystem_path(source_workspace)
    project_dir = source_workspace / PurePosixPath(PROJECT_RELATIVE_PATH).parent
    descriptor = _read_json(source_workspace / PROJECT_RELATIVE_PATH) or {}
    keep = {str(descriptor.get("current_generation") or ""), str(descriptor.get("previous_generation") or "")}
    # The copy's history works as the original's: every journalled step and the
    # editor's recovery point come along (section 8.7 A10).
    from cdmw.services.mesh_history_journal import read_editor_recovery, read_journal

    keep.update(record.generation for record in read_journal(project_dir).records)
    recovery = read_editor_recovery(project_dir)
    if recovery is not None:
        keep.add(str(recovery["generation"]))
    filesystem_path(target_workspace).mkdir(parents=True, exist_ok=False)
    for io_path in sorted(io_source.rglob("*")):
        raise_if_cancelled(stop_event, "Saved work was cancelled.")
        relative = io_path.relative_to(io_source)
        if relative.parts[0].startswith(".baking-"):
            continue
        if io_path.is_symlink():
            raise ValueError("A draft cannot contain linked files.")
        if (relative.parts and project_dir.name == relative.parts[0] and len(relative.parts) > 1
                and relative.parts[1].startswith("generation-") and relative.parts[1] not in keep):
            continue
        if relative.parts and relative.parts[0] == LOCAL_CACHE_DIRNAME:
            continue  # machine-local, regenerable caches (baked mesh maps) stay behind
        io_target = filesystem_path(target_workspace / relative)
        if io_path.is_dir():
            io_target.mkdir(parents=True, exist_ok=True)
        else:
            io_target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(io_path, io_target)


def register_built_mod(
    draft_root: Path | str,
    *,
    mod_root: Path | str,
    entry: ArchiveEntry,
    source_sha256: str,
    draft_manifest_path: Path | str | None,
    zip_path: Path | str | None = None,
    manager_profile: str = "",
    kind: str = "",
    target_paths: Sequence[str] = (),
    stop_event: threading.Event | None = None,
) -> dict[str, object]:
    """Index a finished mod and freeze the draft it was built from.

    The opening entry describes the draft. Explicit targets describe the
    published files, even when the opening mesh was left unchanged.
    """

    root = Path(draft_root).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    record_id = uuid4().hex
    mod_root = Path(mod_root).resolve()
    lineage: dict[str, object] = {"edit_pass": 1, "game_source_sha256": "", "display_name": ""}
    draft_dir = ""
    if draft_manifest_path is not None:
        source_manifest = Path(draft_manifest_path).resolve()
        manifest = read_draft_manifest(source_manifest)
        if manifest is None:
            raise ValueError("This draft can no longer be read.")
        lineage = draft_lineage(manifest)
        frozen = root / f"built-{_slug(mod_root.name)}-{record_id[:8]}"
        try:
            _copy_draft(source_manifest.parent, frozen, stop_event)
            atomic_write_text(frozen / WORKSPACE_MANIFEST_NAME, json.dumps({
                **dict(manifest), "workspace_mode": BUILT_MOD_DRAFT_MODE,
                "mesh_layer_project": PROJECT_RELATIVE_PATH, "built_mod_id": record_id,
                "updated_at": time.time()}, indent=2, sort_keys=True))
        except BaseException:
            shutil.rmtree(filesystem_path(frozen), ignore_errors=True)
            raise
        draft_dir = frozen.name
    record = {
        "id": record_id,
        "display_name": mod_root.name,
        "mod_root": str(mod_root),
        "zip_path": str(zip_path or ""),
        "built_at": time.time(),
        "manager_profile": str(manager_profile or ""),
        "output_kind": str(kind or ""),
        "source_archive_path": str(entry.path),
        "source_package": entry.package_label,
        "source_entry": entry_record(entry),
        "source_sha256": _clean_sha(source_sha256),
        "game_source_sha256": lineage["game_source_sha256"] or (
            _clean_sha(source_sha256) if lineage["edit_pass"] == 1 else ""),
        "edit_pass": lineage["edit_pass"],
        "draft_dir": draft_dir,
        "project_id": str(lineage.get("project_id") or ""),
        "notes": "",
        "targets_complete": bool(target_paths),
        "target_paths": list(target_paths_from_record({"source_archive_path": str(entry.path),
                                                       "targets_complete": True,
                                                       "target_paths": list(target_paths)})),
    }
    with _INDEX_LOCK:
        records = _read_index(root)
        records.append(record)
        _write_index(root, records)
    return record


def register_combined_mod(
    draft_root: Path | str,
    *,
    mod_root: Path | str,
    target_paths: Sequence[str],
    combined_from: Sequence[SavedWorkRow] = (),
    zip_path: Path | str | None = None,
    manager_profile: str = "",
    project_id: str = "",
    display_name: str = "",
) -> dict[str, object]:
    """Index a mod made by Combine into one mod. The combined builds stay listed."""

    paths = target_paths_from_record({"target_paths": list(target_paths)})
    if not paths:
        raise ValueError("A combined mod needs at least one game file.")
    # The list names the first file: a model says more about the mod than its physics or its table.
    paths = tuple(sorted(paths, key=lambda path: not path.casefold().endswith(_MESH_SUFFIXES)))
    root = Path(draft_root).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    folder = Path(mod_root).resolve()
    projects = {row.project_id for row in combined_from if row.project_id}
    record = {
        "id": uuid4().hex,
        "display_name": str(display_name or "").strip() or folder.name,
        "mod_root": str(folder),
        "zip_path": str(zip_path or ""),
        "built_at": time.time(),
        "manager_profile": str(manager_profile or ""),
        "output_kind": "combined",
        "source_archive_path": paths[0],
        "source_package": "",
        "source_entry": {},
        "source_sha256": "",
        "game_source_sha256": "",
        "edit_pass": 0,
        "draft_dir": "",
        "project_id": str(project_id or (projects.pop() if len(projects) == 1 else "")),
        "notes": "",
        "target_paths": list(paths),
        "combined_from": [row.row_id for row in combined_from],
    }
    with _INDEX_LOCK:
        records = _read_index(root)
        records.append(record)
        _write_index(root, records)
    return record


def _mesh_files(mod_root: Path, limit: int = 4096, *, stop_event=None) -> list[Path]:
    from cdmw.core.windows_paths import is_junction

    found: list[Path] = []
    if mod_root.is_symlink() or is_junction(mod_root):
        return found
    for current, dirs, files in os.walk(mod_root):
        raise_if_cancelled(stop_event, "Scanning the mesh folder was cancelled.")
        dirs[:] = sorted(name for name in dirs if not name.startswith(".")
                         and not (Path(current) / name).is_symlink() and not is_junction(Path(current) / name))
        for name in sorted(files):
            raise_if_cancelled(stop_event, "Scanning the mesh folder was cancelled.")
            if name.casefold().endswith(_MESH_SUFFIXES):
                file = Path(current) / name
                if file.is_symlink() or not file.is_file():
                    continue
                found.append(file)
                if len(found) >= limit:
                    return found
    return found


_MATERIAL_SIDECAR_SUFFIX = ".pac_xml"
MAX_FOLDER_MODELS = 64
# An extracted game folder holds far more models than one mod; the user picks from these.
MAX_FOLDER_CATALOGUE = 100_000
MAX_FOLDER_COMPANIONS = 512
MAX_FOLDER_COMPANION_BYTES = 1024 * 1024 * 1024


def _archive_path_in_folder(folder: Path, file: Path) -> str:
    """The game path a loose file stands for, whatever folders wrap the payload."""

    from cdmw.domain.packages.layout import normalize_mod_package_payload_path

    return normalize_mod_package_payload_path(file.relative_to(folder).as_posix()).as_posix().strip("/")


def _loose_files(mod_root: Path, suffixes: tuple[str, ...] = (), limit: int = 65536) -> list[Path]:
    found: list[Path] = []
    for current, dirs, files in os.walk(mod_root):
        dirs[:] = sorted(name for name in dirs if not name.startswith("."))
        for name in sorted(files):
            if not suffixes or name.casefold().endswith(suffixes):
                found.append(Path(current) / name)
                if len(found) >= limit:
                    return found
    return found


def material_sidecar_path_for_mesh(mesh_archive_path: str) -> str:
    """Where the game keeps a skinned mesh's material sidecar."""

    path = str(mesh_archive_path or "").replace("\\", "/").strip("/")
    return re.sub(r"/model/", "/modelproperty/", path, count=1, flags=re.IGNORECASE) + "_xml"


def mesh_path_for_material_sidecar(sidecar_archive_path: str) -> str:
    """The skinned mesh a material sidecar belongs to, or an empty string."""

    path = str(sidecar_archive_path or "").replace("\\", "/").strip("/")
    if not path.casefold().endswith(_MATERIAL_SIDECAR_SUFFIX) or "/modelproperty/" not in path.casefold():
        return ""
    at = path.casefold().index("/modelproperty/")
    return "/".join((path[:at], "model", path[at + len("/modelproperty/"):-len("_xml")]))


def folder_model_files(mod_root: Path, *, limit: int = MAX_FOLDER_CATALOGUE, stop_event=None) -> dict[str, Path]:
    """Pair each picker label with its source. Sidecars alone cannot be opened as a local mesh."""
    paths: dict[str, Path] = {}
    seen: set[str] = set()
    for file in _mesh_files(mod_root, limit=limit + 1, stop_event=stop_event):
        raise_if_cancelled(stop_event, "Scanning the mesh folder was cancelled.")
        path = _archive_path_in_folder(mod_root, file)
        if path.casefold() in seen:
            raise ValueError("This folder holds more than one copy of the same game file. "
                             "Choose the folder of a single mod or variant.")
        if len(paths) >= limit:
            raise ValueError("This folder contains too many models. Choose a smaller folder.")
        seen.add(path.casefold())
        paths[path] = file
    return paths


def folder_model_paths(mod_root: Path | str, *, limit: int = MAX_FOLDER_MODELS) -> list[str]:
    """Game paths of the models a loose folder holds a mesh or a material sidecar for.

    One mod per folder: a parent of several variants names the same game file
    more than once, and continuing it would pick one of them at random.
    """

    folder = Path(mod_root)
    paths: dict[str, str] = {}
    owners: dict[str, Path] = {}

    def add(path: str, file: Path, owner_key: str) -> None:
        if not path:
            return
        previous = owners.setdefault(owner_key, file)
        if previous != file:
            raise ValueError(
                "This folder holds more than one copy of the same game file. "
                "Choose the folder of a single mod or variant."
            )
        paths.setdefault(path.casefold(), path)

    for mesh in _mesh_files(folder, limit=limit * 4):
        path = _archive_path_in_folder(folder, mesh)
        add(path, mesh, path.casefold())
    for sidecar in _loose_files(folder, (_MATERIAL_SIDECAR_SUFFIX,), limit=limit * 4):
        path = _archive_path_in_folder(folder, sidecar)
        add(mesh_path_for_material_sidecar(path), sidecar, path.casefold())
    return list(paths.values())[:limit]


def folder_model_choices(mod_root: Path | str) -> list[str]:
    """Every model of a folder too large to list whole, sorted; empty for a mod-sized folder.

    An extracted game folder holds thousands of models. Listing 64 of them at
    random helps nobody, so the caller asks which ones to add.
    """

    folder = Path(mod_root).expanduser().resolve()
    if not folder.is_dir():
        raise ValueError("Choose an existing mod folder.")
    paths = folder_model_paths(folder, limit=MAX_FOLDER_CATALOGUE)
    return sorted(paths, key=str.casefold) if len(paths) > MAX_FOLDER_MODELS else []


_MATERIAL_NAME = re.compile(rb'_materialName="([^"]{1,96})"')


def folder_model_shaders(
    mod_root: Path | str,
    model_paths: Sequence[str],
    *,
    stop_event: threading.Event | None = None,
) -> dict[str, tuple[str, ...]]:
    """The shaders each model's material sidecar in the folder names, in first-use order.

    Lets the model picker answer "which of these use the net veil shader".
    A model the folder has only a mesh for maps to an empty tuple.
    """

    folder = Path(mod_root).expanduser().resolve()
    files = _FolderFiles(folder, stop_event)
    shaders: dict[str, tuple[str, ...]] = {}
    for path in model_paths:
        raise_if_cancelled(stop_event, "Saved work was cancelled.")
        sidecar = files.find(material_sidecar_path_for_mesh(path).casefold())
        names: dict[str, None] = {}
        if sidecar is not None:
            try:
                data = sidecar.read_bytes()
            except OSError:
                data = b""
            for match in _MATERIAL_NAME.finditer(data):
                names.setdefault(match.group(1).decode("utf-8", "replace"))
        shaders[path] = tuple(names)
    return shaders


def _guess_archive_path(relative: PurePosixPath) -> str:
    parts = list(relative.parts)
    if parts and parts[0].casefold() == "files":
        parts = parts[1:]
    if parts and parts[0].isdigit():
        parts = parts[1:]
    return "/".join(parts)


def add_built_mod_folder(
    draft_root: Path | str,
    mod_root: Path | str,
    *,
    project_id: str = "",
    model_paths: Sequence[str] | None = None,
) -> dict[str, object]:
    """List a mod folder made before saved drafts existed, or by someone else.

    ``model_paths`` names the models to list from a folder too large to list
    whole (see ``folder_model_choices``). Such a folder is not one export, so
    its export history is not looked up; that lookup hashes every file.
    """

    from cdmw.core.mod_export_history import mod_metadata_path

    folder = Path(mod_root).expanduser().resolve()
    if not folder.is_dir():
        raise ValueError("Choose an existing mod folder.")
    root = Path(draft_root).expanduser().resolve()
    if model_paths is not None:
        held = {path.casefold(): path for path in folder_model_paths(folder, limit=MAX_FOLDER_CATALOGUE)}
        chosen = {str(path or "").replace("\\", "/").strip("/").casefold() for path in model_paths}
        if not chosen or len(chosen) > MAX_FOLDER_MODELS or not chosen <= set(held):
            raise ValueError("Choose between 1 and 64 models that this folder contains.")
        metadata, source_path = {}, ""
        source_paths = [path for key, path in held.items() if key in chosen]
    else:
        metadata = _read_json(mod_metadata_path(folder, "mesh-editor-session.json")) or {}
        source_path = str(metadata.get("source_path") or "").replace("\\", "/").strip("/")
        # A folder of loose files lists every model it has a mesh or a material
        # sidecar for; a material-only mod continues over the game's own mesh.
        source_paths = [source_path] if source_path else (folder_model_paths(folder) or _archive_group_mesh_paths(folder)[:1])
    if not source_paths:
        raise ValueError("This mod changes no model, so there is nothing to continue here. Drafts & Mods lists mods with a "
                         "changed model; My mods > Mod Management lists every mod.")
    with _INDEX_LOCK:
        records = _read_index(root)
        listed = {str(record.get("source_archive_path") or "").casefold() for record in records
                  if Path(str(record.get("mod_root") or "")).resolve() == folder}
        targets = target_paths_from_record({"target_paths": metadata.get("target_paths")})
        added = [{
            "id": uuid4().hex,
            "display_name": folder.name if len(source_paths) == 1 else f"{folder.name} - {PurePosixPath(path).stem}",
            "mod_root": str(folder),
            "zip_path": "",
            "built_at": folder.stat().st_mtime,
            "manager_profile": "",
            "output_kind": "added_folder",
            "source_archive_path": path,
            "source_package": "",
            "source_entry": {},
            "source_sha256": _clean_sha(metadata.get("source_sha256")) if path == source_path else "",
            "game_source_sha256": "",
            "edit_pass": 0,
            "draft_dir": "",
            "project_id": str(project_id or ""),
            "notes": "",
            "targets_complete": bool(targets and path == source_path),
            "target_paths": list(targets) if targets and path == source_path else list(target_paths_from_record({
                "source_archive_path": path,
                "target_paths": [item.get("path") for item in metadata.get("assets") or ()
                                 if isinstance(item, Mapping)] if path == source_path else [],
            })),
        } for path in source_paths if path.casefold() not in listed]
        if not added:
            raise ValueError("This mod folder is already in the list.")
        _write_index(root, [*records, *added])
    return added[0]


def _archive_group_mesh_paths(mod_root: Path) -> list[str]:
    from cdmw.core.archive_format import parse_archive_pamt

    paths: list[str] = []
    for pamt in sorted(Path(mod_root).glob("*/0.pamt")):
        try:
            entries = parse_archive_pamt(pamt)
        except Exception:
            continue
        paths.extend(entry.path for entry in entries if entry.path.casefold().endswith(_MESH_SUFFIXES))
    return paths


def mod_brings_its_model(row: SavedWorkRow) -> bool:
    """Whether the mod folder holds the model of ``row`` itself, as a loose file or in its archive.

    A new item's mod adds a model the game does not have, so that model is not missing.
    """

    if local_built_mod_mesh_path(row) is not None:
        return True
    if not row.is_built_mod or row.manifest_path is not None or row.mod_root is None:
        return False
    wanted = str(row.for_continuation().source_archive_path or "").replace("\\", "/").strip("/").casefold()
    return bool(wanted) and wanted in {path.casefold() for path in _archive_group_mesh_paths(Path(row.mod_root))}


def local_built_mod_mesh_path(row: SavedWorkRow) -> Path | None:
    """Return the loose mesh path inside ``row.mod_root`` when present, or None."""

    if not row.is_built_mod or row.manifest_path is not None or row.mod_root is None:
        return None
    folder = Path(row.mod_root)
    if not folder.is_dir():
        return None
    wanted = str(row.for_continuation().source_archive_path or "").replace("\\", "/").strip("/").casefold()
    if not wanted:
        return None
    candidate = _FolderFiles(folder.resolve()).find(wanted)
    if candidate is not None and candidate.is_file() and not candidate.is_symlink():
        return candidate
    return None


def read_built_mod_mesh(
    mod_root: Path | str,
    archive_path: str,
    *,
    stop_event: threading.Event | None = None,
) -> bytes:
    """Read the finished mesh for ``archive_path`` from a loose or DMM mod folder."""

    data = _find_built_mod_file(mod_root, archive_path, stop_event=stop_event)
    if data is None:
        raise ValueError("The mod folder no longer contains the edited mesh.")
    return data


class _FolderFiles:
    """A mod folder's loose files by game path: one walk per file type, however many lookups.

    Continuing one model asks for its mesh, its sidecar and every texture the
    sidecar names. Walking an extracted game folder once per question takes
    minutes; this walks it once per extension.
    """

    def __init__(self, folder: Path, stop_event: threading.Event | None = None) -> None:
        self.folder = folder
        self._stop_event = stop_event
        self._by_suffix: dict[str, dict[str, list[tuple[str, Path]]]] = {}

    def find(self, wanted: str) -> Path | None:
        suffix = PurePosixPath(wanted).suffix
        names = self._by_suffix.get(suffix)
        if names is None:
            names = {}
            for candidate in _loose_files(self.folder, (suffix,) if suffix else (), limit=MAX_FOLDER_CATALOGUE * 16):
                raise_if_cancelled(self._stop_event, "Saved work was cancelled.")
                relative = candidate.relative_to(self.folder).as_posix().casefold()
                names.setdefault(relative.rsplit("/", 1)[-1], []).append((relative, candidate))
            self._by_suffix[suffix] = names
        # Walk order, as before: the first file whose path ends with the game path.
        for relative, candidate in names.get(wanted.rsplit("/", 1)[-1], ()):
            if relative == wanted or relative.endswith("/" + wanted):
                return candidate
        return None


def _find_built_mod_file(
    mod_root: Path | str,
    archive_path: str,
    *,
    stop_event: threading.Event | None = None,
    files: _FolderFiles | None = None,
) -> bytes | None:
    """One file of a loose or DMM mod folder by its game path, or None.

    ``files`` shares one walk of the folder between several lookups.
    """

    folder = Path(mod_root).resolve()
    if not folder.is_dir():
        raise ValueError("The mod folder no longer exists.")
    wanted = str(archive_path or "").replace("\\", "/").strip("/").casefold()
    if files is None or files.folder != folder:
        files = _FolderFiles(folder, stop_event)
    candidate = files.find(wanted)
    if candidate is not None:
        return candidate.read_bytes()
    from cdmw.core.archive_format import parse_archive_pamt
    from cdmw.services.archive_read_service import read_archive_entry_data

    for pamt in sorted(folder.glob("*/0.pamt")):
        raise_if_cancelled(stop_event, "Saved work was cancelled.")
        try:
            entries = parse_archive_pamt(pamt)
        except Exception:
            continue
        for entry in entries:
            if entry.path.replace("\\", "/").strip("/").casefold() == wanted:
                return read_archive_entry_data(entry, stop_event=stop_event)[0]
    return None


def _material_texture_paths(sidecar: bytes) -> list[str]:
    """Texture game paths a material sidecar names, in document order."""

    from cdmw.domain.pac_xml_editor import decode_pac_xml_payload

    try:
        text, _format = decode_pac_xml_payload(sidecar)
    except Exception:
        return []
    paths: dict[str, str] = {}
    for match in re.finditer(r'\b_path="([^"]+)"', text):
        path = match.group(1).replace("\\", "/").strip("/")
        if path:
            paths.setdefault(path.casefold(), path)
    return list(paths.values())


def built_mod_companion_entries(
    draft_root: Path | str,
    row: SavedWorkRow,
    live_entry: ArchiveEntry,
    game_entry_for_path: Callable[[str], ArchiveEntry | None],
    *,
    edited_note: str,
    added_note: str = "",
    stop_event: threading.Event | None = None,
    files: _FolderFiles | None = None,
) -> tuple[ArchiveEntry, ...]:
    """The mod folder's own material sidecar and the textures that sidecar names.

    A file that equals the current game file is left to the game. One that
    replaces a game file takes that file's archive location; one the game does
    not have is an added file beside the mesh, as Build Mod records them.
    """

    from cdmw.services.archive_read_service import read_archive_entry_data

    folder = row.mod_root or row.folder
    sidecar_path = material_sidecar_path_for_mesh(row.source_archive_path)
    if files is None:
        files = _FolderFiles(Path(folder).resolve(), stop_event)
    sidecar = _find_built_mod_file(folder, sidecar_path, stop_event=stop_event, files=files)
    wanted = [(sidecar_path, sidecar)] if sidecar is not None else []
    if sidecar is None:
        # Without its own sidecar the mod can still replace textures the game's one names.
        game_sidecar = game_entry_for_path(sidecar_path)
        if game_sidecar is not None:
            sidecar = read_archive_entry_data(game_sidecar, stop_event=stop_event)[0]
    for texture in _material_texture_paths(sidecar or b"")[:MAX_FOLDER_COMPANIONS]:
        data = _find_built_mod_file(folder, texture, stop_event=stop_event, files=files)
        if data is not None:
            wanted.append((texture, data))
    companions: list[ArchiveEntry] = []
    total = 0
    for path, data in wanted:
        raise_if_cancelled(stop_event, "Saved work was cancelled.")
        total += len(data)
        if total > MAX_FOLDER_COMPANION_BYTES:
            raise ValueError("The mod folder's material files exceed the 1 GiB limit.")
        digest = hashlib.sha256(data).hexdigest()
        game_entry = game_entry_for_path(path)
        if game_entry is not None:
            if hashlib.sha256(read_archive_entry_data(game_entry, stop_event=stop_event)[0]).hexdigest() == digest:
                continue
            base, note = game_entry, edited_note
        else:
            base = replace(live_entry, path=path, offset=0, comp_size=0, orig_size=len(data))
            note = added_note or edited_note
        copy_path = _save_built_mod_copy(draft_root, PurePosixPath(path).name, data, digest)
        companions.append(replace(base, prepared_path=copy_path, prepared_sha256=digest, prepared_size=len(data),
                                  prepared_note=note, content_analysis_json_path=None,
                                  content_analysis_text_path=None, content_analysis_version=""))
    return tuple(companions)


def save_built_mod_mesh_copy(
    draft_root: Path | str,
    row: SavedWorkRow,
    data: bytes,
) -> Path:
    """Keep the finished mesh that starts a new edit pass beside the drafts."""

    return _save_built_mod_copy(draft_root, PurePosixPath(row.source_archive_path).name or "mesh", data,
                                hashlib.sha256(data).hexdigest())


def _save_built_mod_copy(draft_root: Path | str, name: str, data: bytes, digest: str) -> Path:
    root = Path(draft_root).expanduser().resolve() / "built_mod_meshes"
    root.mkdir(parents=True, exist_ok=True)
    target = root / f"{digest[:16]}-{name}"
    if not target.is_file() or _sha256_file(target) != digest:
        temporary = target.with_name(target.name + f".{uuid4().hex[:8]}.tmp")
        temporary.write_bytes(data)
        os.replace(temporary, target)
    return target


@dataclass(frozen=True, slots=True)
class SavedWorkLaunch:
    """What to open for Continue editing, prepared off the UI thread."""

    row: SavedWorkRow
    selected_entry: ArchiveEntry
    replacements: tuple[ArchiveEntry, ...]
    resume_manifest_path: Path | None
    draft_request: MeshDraftRequest
    game_updated: bool = False


def prepare_saved_work_launch(
    draft_root: Path | str,
    row: SavedWorkRow,
    live_entry: ArchiveEntry,
    *,
    edited_note: str,
    added_note: str = "",
    game_entry_for_path: Callable[[str], ArchiveEntry | None] | None = None,
    stop_event: threading.Event | None = None,
) -> SavedWorkLaunch:
    """Choose the source bytes and draft for continuing ``row`` over ``live_entry``.

    ``live_entry`` is the current game file at the row's path. Saved copies
    replace its bytes when the draft started from a different version.
    ``game_entry_for_path`` finds the game's material files, so a mod folder's
    own sidecar and textures can stand in for them.
    """

    from cdmw.services.archive_read_service import read_archive_entry_data

    row = row.for_continuation()
    current = hashlib.sha256(read_archive_entry_data(live_entry, stop_event=stop_event)[0]).hexdigest()
    game_updated = saved_work_status(row, found=True, current_sha256=current) == STATUS_GAME_UPDATED
    if row.is_built_mod and row.manifest_path is None:
        files = _FolderFiles(Path(row.mod_root or row.folder).resolve(), stop_event)
        companions = (built_mod_companion_entries(
            draft_root, row, live_entry, game_entry_for_path,
            edited_note=edited_note, added_note=added_note, stop_event=stop_event, files=files,
        ) if game_entry_for_path is not None else ())
        data = _find_built_mod_file(row.mod_root or row.folder, row.source_archive_path, stop_event=stop_event,
                                    files=files)
        if data is None:
            folder = row.mod_root or row.folder
            if not companions and _find_built_mod_file(
                    folder, material_sidecar_path_for_mesh(row.source_archive_path), stop_event=stop_event,
                    files=files) is None:
                raise ValueError("The mod folder no longer contains the edited mesh.")
            # A material-only mod: the game's mesh with the mod's sidecar and textures.
            # Extracted files that still equal the game's open as the game's own model.
            request = MeshDraftRequest(edit_pass=max(1, row.edit_pass) + 1 if companions else 1,
                                       display_name=row.display_name,
                                       game_source_sha256=row.game_source_sha256 or current,
                                       baseline_entries=companions, project_id=row.project_id)
            return SavedWorkLaunch(row, live_entry, companions, None, request, game_updated)
        copy_path = save_built_mod_mesh_copy(draft_root, row, data)
        selected = replace(live_entry, prepared_path=copy_path, prepared_sha256=hashlib.sha256(data).hexdigest(),
                           prepared_size=len(data), prepared_note=edited_note, content_analysis_json_path=None,
                           content_analysis_text_path=None, content_analysis_version="")
        request = MeshDraftRequest(edit_pass=max(1, row.edit_pass) + 1, display_name=row.display_name,
                                   game_source_sha256=row.game_source_sha256, baseline_entries=companions,
                                   project_id=row.project_id)
        return SavedWorkLaunch(row, selected, (selected, *companions), None, request, game_updated)
    manifest = read_draft_manifest(row.manifest_path or "")
    if manifest is None:
        raise ValueError("This draft can no longer be read.")
    lineage = draft_lineage(manifest)
    project = Path(str(manifest.get("mesh_layer_project") or PROJECT_RELATIVE_PATH))
    if not project.is_absolute():
        project = Path(row.manifest_path).parent / project
    if not row.is_built_mod and lineage["edit_pass"] == 1 and current == row.source_sha256:
        request = MeshDraftRequest(edit_pass=1, display_name=row.display_name,
                                   game_source_sha256=lineage["game_source_sha256"],
                                   resume_manifest_path=row.manifest_path, project_id=row.project_id)
        return SavedWorkLaunch(row, live_entry, (), row.manifest_path, request, game_updated)
    if not isinstance(manifest.get("baseline"), Mapping):
        raise ValueError(
            "This draft was made from another version of the game file and has no saved copy of it."
        )
    selected, companions = draft_baseline_entries(row.manifest_path, live_entry, edited_note=edited_note)
    if row.is_built_mod:
        # Continue in a new draft, so the mod's own saved state stays as built.
        request = MeshDraftRequest(edit_pass=lineage["edit_pass"], display_name=row.display_name,
                                   game_source_sha256=lineage["game_source_sha256"],
                                   seed_project_path=project.resolve(), baseline_entries=companions,
                                   project_id=row.project_id)
        return SavedWorkLaunch(row, selected, (selected, *companions), None, request, game_updated)
    request = MeshDraftRequest(edit_pass=lineage["edit_pass"], display_name=row.display_name,
                               game_source_sha256=lineage["game_source_sha256"],
                               resume_manifest_path=row.manifest_path, project_id=row.project_id)
    return SavedWorkLaunch(row, selected, (selected, *companions), row.manifest_path, request, game_updated)


__all__ = [
    "BUILT_MOD_DRAFT_MODE",
    "DRAFT_MODE",
    "DRAFT_ORIGIN",
    "KIND_BUILT_MOD",
    "KIND_DRAFT",
    "KIND_ITEM_PACKAGE",
    "MeshDraftPlan",
    "MeshDraftRequest",
    "SAVED_WORK_LOCK",
    "STATUS_CHECKING",
    "STATUS_GAME_NOT_LOADED",
    "STATUS_GAME_UPDATED",
    "STATUS_LOCAL_ONLY",
    "STATUS_MATCHES",
    "STATUS_MOD_MISSING",
    "STATUS_ORIGINAL_UNKNOWN",
    "STATUS_PACKAGE_FOUND",
    "STATUS_PACKAGE_MISSING",
    "STATUS_SOURCE_MISSING",
    "SavedWorkLaunch",
    "SavedWorkProject",
    "SavedWorkRow",
    "add_built_mod_folder",
    "built_mod_companion_entries",
    "folder_model_choices",
    "folder_model_paths",
    "folder_model_shaders",
    "material_sidecar_path_for_mesh",
    "mesh_path_for_material_sidecar",
    "assign_project",
    "clean_name",
    "clean_notes",
    "create_project",
    "default_display_name",
    "delete_project",
    "delete_saved_draft",
    "draft_baseline_entries",
    "draft_lineage",
    "duplicate_saved_draft",
    "ensure_session_draft_workspace",
    "entry_from_record",
    "entry_record",
    "list_projects",
    "list_saved_work",
    "local_built_mod_mesh_path",
    "mod_brings_its_model",
    "name_session_draft",
    "plan_session_draft",
    "prepare_saved_work_launch",
    "read_built_mod_mesh",
    "read_draft_manifest",
    "register_built_mod",
    "remove_built_mod_from_list",
    "rename_project",
    "rename_saved_work",
    "save_built_mod_mesh_copy",
    "saved_work_status",
    "update_saved_work_details",
]
