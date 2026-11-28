"""Conservative background maintenance for CDMW's disposable session data."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
from typing import Sequence

from cdmw.core.atomic_file import atomic_write_text
from cdmw.core.owned_temp import (
    OWNER_MARKER,
    RETIRED_PREFIX,
    cleanup_owned_temp_directory,
    owned_temp_directory_is_protected,
)
from cdmw.core.temp_cache import AUDIO_AUDITION_CACHE_DIRNAME, GENERATED_MATERIALS_CACHE_DIRNAME

_SESSION_PREFIXES = ("cdmw_effect_workspace_", "cdmw_effect_placement_", "cdmw_preview_session_output_", "cdmw_new_item_model_")
_MODEL_PREVIEW_TRANSIENT_PREFIXES = ("cdmw_rust_preview_", "cdmw_dotnet_preview_")
_MODEL_PREVIEW_PACKAGE_RE = re.compile(r"^package_\d+_[0-9a-f]{8}$")
_LEGACY_GENERATED_DIRS = (
    "cdmw_synthetic_materials", "cdmw_baked_material_atlases", "cdmw_gltf_imports",
    "cdmw_gltf_uv_bakes", "cdmw_material_combiner", "cdmw-shader-preview-v1",
    "cdmw-material-authority-artifacts-v1",
    "cdmw_effect_placement",
)
_logger = logging.getLogger(__name__)


def maintain_temp_data(
    *, cache_roots: Sequence[Path], report_path: Path, temp_root: Path | None = None,
    cache_pruning: dict | None = None,
) -> dict:
    """Remove only abandoned marked roots; record unverified leftovers without adopting them."""
    temporary = Path(temp_root or tempfile.gettempdir()).resolve()
    report = {
        "schema": "cdmw_temp_data_cleanup_v1", "checked_at": time.time(),
        "removed_roots": 0, "preserved_roots": 0, "deferred_roots": 0, "details": [],
        "cache_pruning": cache_pruning or {},
    }

    def record(path: Path, outcome: str) -> None:
        key = {"removed": "removed_roots", "cleanup_failed": "deferred_roots"}.get(outcome, "preserved_roots")
        report[key] += 1
        if len(report["details"]) < 64:
            report["details"].append({"path": str(path), "outcome": outcome})

    def children(parent: Path) -> tuple[Path, ...]:
        try:
            if parent.is_symlink() or parent.resolve() != parent.absolute():
                record(parent, "redirected_root")
                return ()
            return tuple(parent.iterdir())
        except FileNotFoundError:
            return ()
        except OSError:
            record(parent, "inaccessible_root")
            return ()

    candidates = {path for path in children(temporary) if path.name.startswith((*_SESSION_PREFIXES, RETIRED_PREFIX))}
    for cache_root in cache_roots:
        parent = Path(cache_root).absolute() / GENERATED_MATERIALS_CACHE_DIRNAME
        candidates.update(path for path in children(parent) if path.name.startswith(("run-", RETIRED_PREFIX)))
    for path in sorted(candidates):
        if owned_temp_directory_is_protected(path):
            try:
                outcome = "active_recent_or_unverified" if (path / OWNER_MARKER).is_file() else "unmarked_leftover"
            except OSError:
                outcome = "inaccessible_root"
            record(path, outcome)
        elif cleanup_owned_temp_directory(path, abandoned_only=True):
            record(path, "removed")
        else:
            record(path, "cleanup_failed")

    # Older releases used unmarked shared roots. A folder name alone does not
    # establish ownership, and another version may still be using those files.
    for name in _LEGACY_GENERATED_DIRS:
        path = temporary / name
        try:
            if path.exists():
                record(path, "legacy_unmanaged_cache")
        except OSError:
            record(path, "inaccessible_root")

    from cdmw.rendering.native_preview_temp import sweep_abandoned_preview_jobs

    report["removed_native_preview_jobs"] = sweep_abandoned_preview_jobs(temporary)
    for path in children(temporary):
        if path.name.startswith("cdmw_preview_core_"):
            record(path, "retained_native_preview_job")
    try:
        atomic_write_text(report_path, json.dumps(report, indent=2) + "\n")
    except OSError:
        _logger.warning("Could not save temporary-data cleanup report to %s", report_path, exc_info=True)
    _logger.info("Temporary-data cleanup: %s", {key: value for key, value in report.items() if key != "details"})
    return report


# ``workspace\temp`` belongs to one copy of CDMW and nothing else writes there.
# Folders a live process uses were touched since it started, so an entry no
# file in which changed for a day is a leftover from a crash or a kill.
WORKSPACE_TEMP_MAX_AGE_SECONDS = 24 * 60 * 60
_WORKSPACE_TEMP_SCAN_LIMIT = 20_000


def _newest_mtime(path: Path) -> float | None:
    """Newest modification time under ``path``; None when it cannot be told."""

    try:
        if _is_link_or_junction(path):
            return None
        newest = path.lstat().st_mtime
    except OSError:
        return None
    if not path.is_dir():
        return newest
    pending, seen = [path], 0
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    seen += 1
                    if seen > _WORKSPACE_TEMP_SCAN_LIMIT:
                        return None
                    entry_path = Path(entry.path)
                    if entry.is_symlink() or _is_link_or_junction(entry_path):
                        return None
                    stat = entry.stat(follow_symlinks=False)
                    newest = max(newest, stat.st_mtime)
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(entry_path)
        except OSError:
            return None
    return newest


def _is_link_or_junction(path: Path) -> bool:
    try:
        return path.is_symlink() or getattr(path, "is_junction", lambda: False)()
    except OSError:
        return True


def migrate_legacy_audio_audition_cache(app_root: Path, cache_root: Path) -> dict:
    """Move cached audition WAVs from legacy ``<app_root>/audio_audition_cache`` into ``workspace/cache/audio_audition``."""

    legacy = Path(app_root) / "audio_audition_cache"
    dest = Path(cache_root) / AUDIO_AUDITION_CACHE_DIRNAME
    report = {"moved": 0, "removed_legacy_dir": False}
    try:
        if _is_link_or_junction(legacy) or not legacy.is_dir():
            return report
        children = tuple(legacy.iterdir())
    except OSError:
        return report

    for child in children:
        try:
            if _is_link_or_junction(child) or not child.is_file():
                continue
            lower_name = child.name.lower()
            if lower_name.endswith(".part.wav"):
                child.unlink(missing_ok=True)
                continue
            if child.suffix.lower() != ".wav":
                continue
            dest.mkdir(parents=True, exist_ok=True)
            target = dest / child.name
            if target.exists():
                child.unlink(missing_ok=True)
            else:
                shutil.move(str(child), str(target))
                report["moved"] += 1
        except OSError:
            continue

    try:
        legacy.rmdir()
        report["removed_legacy_dir"] = True
    except OSError:
        report["removed_legacy_dir"] = not legacy.exists()
    return report


def prune_stale_model_preview_transients(
    model_preview_root: Path,
    *,
    max_age_seconds: float = WORKSPACE_TEMP_MAX_AGE_SECONDS,
    now: float | None = None,
) -> dict:
    """Remove orphaned ``cdmw_rust_preview_*`` / ``cdmw_dotnet_preview_*`` transient directories."""

    root = Path(model_preview_root)
    cutoff = (time.time() if now is None else now) - max_age_seconds
    report = {"removed": 0, "kept": 0, "failed": 0}
    try:
        if _is_link_or_junction(root) or not root.is_dir():
            return report
        children = tuple(root.iterdir())
    except OSError:
        return report
    for path in children:
        try:
            if not (path.name.startswith(_MODEL_PREVIEW_TRANSIENT_PREFIXES) or _MODEL_PREVIEW_PACKAGE_RE.match(path.name)):
                continue
            if _is_link_or_junction(path) or not path.is_dir() or (path / OWNER_MARKER).exists():
                report["kept"] += 1
                continue
            newest = _newest_mtime(path)
            if newest is None or newest >= cutoff:
                report["kept"] += 1
                continue
            shutil.rmtree(path)
            report["removed"] += 1
        except OSError:
            report["failed"] += 1
    return report


def prune_stale_workspace_temp(
    root: Path, *, max_age_seconds: float = WORKSPACE_TEMP_MAX_AGE_SECONDS, now: float | None = None,
    keep: Sequence[str] = (),
) -> dict:
    """Remove top-level entries of ``workspace\temp`` untouched for a day.

    Owner-marked folders are left to :func:`maintain_temp_data`, ``_MEI*``
    runtime unpacks are left to :mod:`cdmw.app.pyinstaller_runtime`, links are
    never followed or removed, and an entry whose age cannot be told stays.
    """

    root = Path(root)
    cutoff = (time.time() if now is None else now) - max_age_seconds
    report = {"removed": 0, "kept": 0, "failed": 0}
    try:
        children = tuple(root.iterdir())
    except OSError:
        return report
    for path in children:
        try:
            if (
                path.name in keep
                or path.name.startswith("_MEI")
                or _is_link_or_junction(path)
                or (path.is_dir() and (path / OWNER_MARKER).exists())
            ):
                report["kept"] += 1
                continue
            newest = _newest_mtime(path)
            if newest is None or newest >= cutoff:
                report["kept"] += 1
                continue
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
            report["removed"] += 1
        except OSError:
            report["failed"] += 1
    return report
