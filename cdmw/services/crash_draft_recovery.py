"""Drafts to offer after CDMW itself closed unexpectedly (P4 V4).

An unclean exit used to leave only a crash report; a draft was offered again
only when the same game file was opened. The next start now finds the drafts
autosaved while the session that died was running and offers them.

Mesh Editor drafts, `.cdmwproj` project workspaces (plan #6: the project file and
each adopted component's files) and studio autosaves (the UI & HUD Studio's and
Atmosphere & Weather's drafts) saved inside the dead session's heartbeat window are
found. Nothing is changed or deleted; recovery is offered per item. A mesh opened
from disk never autosaves, so there is nothing to recover for it, and nothing is
claimed.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

#: A draft written up to this long after the last heartbeat still belongs to
#: the session (heartbeats are periodic; the autosave may follow the last one).
HEARTBEAT_GRACE_SECONDS = 120.0


def read_heartbeat(path: Path | str) -> dict[str, object] | None:
    """The heartbeat a session left, or None when there is none or it is unreadable."""

    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return dict(payload) if isinstance(payload, Mapping) else None


def session_window(heartbeat: Mapping[str, object]) -> tuple[float, float] | None:
    """(start, end) of the session in epoch seconds, from its heartbeat."""

    try:
        started = float(str(heartbeat.get("started_at") or "").strip())
        last_beat = float(heartbeat.get("last_beat_epoch") or 0.0)
    except (TypeError, ValueError):
        return None
    if started > 1e11:  # the session id carries milliseconds
        started /= 1000.0
    if started <= 0 or last_beat <= 0 or last_beat < started:
        return None
    return started, last_beat + HEARTBEAT_GRACE_SECONDS


def drafts_saved_during(heartbeat: Mapping[str, object], draft_root: Path | str) -> tuple[object, ...]:
    """Mesh Editor drafts saved while the session of ``heartbeat`` ran, newest first."""

    from cdmw.services.mesh_saved_work_service import KIND_DRAFT, list_saved_work

    window = session_window(heartbeat)
    if window is None or bool(heartbeat.get("clean_shutdown")):
        return ()
    start, end = window
    return tuple(
        row for row in list_saved_work(draft_root)
        if row.kind == KIND_DRAFT and row.has_draft and start <= float(row.saved_at) <= end
    )


#: Kinds of recoverable work.
KIND_MESH_DRAFT = "mesh_draft"
KIND_PROJECT = "project"
KIND_STUDIO_AUTOSAVE = "studio_autosave"
_MAX_SCANNED_FILES = 20_000


@dataclass(frozen=True, slots=True)
class RecoverableWork:
    """One thing saved while the session that died ran (crash offer row)."""

    kind: str
    display_name: str
    saved_at: float
    folder: Path
    #: Project components whose files changed in the window (ids), for per-component prompts.
    components: tuple[str, ...] = ()
    source_archive_path: str = ""
    row: object = None


def _in_window(stamp: float, window: tuple[float, float]) -> bool:
    return window[0] <= stamp <= window[1]


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _newest_file(folder: Path, window: tuple[float, float]) -> float:
    """The newest modification inside `folder` that falls in the window (0 when none)."""

    newest = 0.0
    try:
        paths = folder.rglob("*")
        for number, path in enumerate(paths):
            if number >= _MAX_SCANNED_FILES:
                break
            if path.is_symlink() or not path.is_file():
                continue
            stamp = _mtime(path)
            if _in_window(stamp, window) and stamp > newest:
                newest = stamp
    except OSError:
        return newest
    return newest


def projects_saved_during(heartbeat: Mapping[str, object], project_dirs: Iterable[Path | str]
                          ) -> tuple[RecoverableWork, ...]:
    """`.cdmwproj` workspaces whose project file or adopted components were saved while the
    session of `heartbeat` ran, newest first. Linked components live elsewhere and are
    not scanned; `.cdmw-local/` caches are never offered."""

    from cdmw.services.cdmwproj_service import component_root, open_project

    window = session_window(heartbeat)
    if window is None or bool(heartbeat.get("clean_shutdown")):
        return ()
    found = []
    for folder in project_dirs:
        folder = Path(folder)
        try:
            project = open_project(folder)
        except (OSError, ValueError):
            continue
        stamps = []
        project_stamp = _mtime(folder / "cdmwproj.json")
        if _in_window(project_stamp, window):
            stamps.append(project_stamp)
        changed = []
        for component in project.components:
            if component.linked:
                continue
            try:
                root = component_root(folder, component)
            except (OSError, ValueError):
                continue
            if root is None or not root.is_dir():
                continue
            stamp = _newest_file(root, window)
            if stamp:
                changed.append(component.id)
                stamps.append(stamp)
        if stamps:
            found.append(RecoverableWork(KIND_PROJECT, project.name, max(stamps), folder, tuple(changed)))
    return tuple(sorted(found, key=lambda item: item.saved_at, reverse=True))


def default_studio_autosaves() -> tuple[tuple[str, Path], ...]:
    """(studio name, autosave file) for the studios that keep one in the CDMW folder."""

    found = []
    try:
        from cdmw.services.ui_hud_export import draft_path

        found.append(("UI & HUD Studio", draft_path()))
    except (ImportError, OSError, RuntimeError, ValueError):
        pass
    return tuple(found)


def autosaves_saved_during(heartbeat: Mapping[str, object], autosaves: Iterable[tuple[str, Path | str]]
                           ) -> tuple[RecoverableWork, ...]:
    """Studio autosave files written while the session of `heartbeat` ran, newest first."""

    window = session_window(heartbeat)
    if window is None or bool(heartbeat.get("clean_shutdown")):
        return ()
    found = []
    for name, path in autosaves:
        path = Path(path)
        stamp = _mtime(path) if path.is_file() and not path.is_symlink() else 0.0
        if stamp and _in_window(stamp, window):
            found.append(RecoverableWork(KIND_STUDIO_AUTOSAVE, str(name), stamp, path.parent))
    return tuple(sorted(found, key=lambda item: item.saved_at, reverse=True))


def recoverable_work_during(heartbeat: Mapping[str, object], draft_root: Path | str, *,
                            project_dirs: Iterable[Path | str] | None = None,
                            autosaves: Iterable[tuple[str, Path | str]] | None = None
                            ) -> tuple[RecoverableWork, ...]:
    """Everything worth offering after an unclean exit, newest first: Mesh Editor drafts,
    project workspaces (by default those this PC knows, `cdmwproj_workspaces.json`) and
    studio autosaves."""

    rows = [RecoverableWork(KIND_MESH_DRAFT, str(getattr(row, "display_name", "") or ""), float(row.saved_at),
                            Path(row.folder), source_archive_path=str(getattr(row, "source_archive_path", "") or ""),
                            row=row)
            for row in drafts_saved_during(heartbeat, draft_root)]
    if project_dirs is None:
        from cdmw.services.cdmwproj_service import list_workspaces

        try:
            project_dirs = [item.folder for item in list_workspaces(draft_root) if item.available]
        except (OSError, ValueError):
            project_dirs = []
    rows.extend(projects_saved_during(heartbeat, project_dirs))
    rows.extend(autosaves_saved_during(heartbeat, default_studio_autosaves() if autosaves is None else autosaves))
    return tuple(sorted(rows, key=lambda item: item.saved_at, reverse=True))


__all__ = [
    "HEARTBEAT_GRACE_SECONDS", "KIND_MESH_DRAFT", "KIND_PROJECT", "KIND_STUDIO_AUTOSAVE", "RecoverableWork",
    "autosaves_saved_during", "default_studio_autosaves", "drafts_saved_during", "projects_saved_during",
    "read_heartbeat", "recoverable_work_during", "session_window",
]
