"""The folder the user keeps CDMW's workspace in (Settings > Paths).

A choice is saved beside the settings (``workspace_location.json``) and takes effect at
the next start, before anything is open: :func:`apply_pending_workspace_change` brings
the existing files along and only then switches. On the same drive the files are moved,
which is a rename and takes no time; to another drive they are copied, and the earlier
ones stay where they are. A start that fails or is stopped halfway keeps the earlier
folder, and nothing the user made is ever deleted.

``temp`` and ``cache`` never come along: CDMW rebuilds them, and prepared cache files
name each other by their full path.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from cdmw.app import app_folder
from cdmw.app.app_folder import (
    WORKSPACE_DIRNAME,
    WORKSPACE_LOCATION_FILENAME,
    AppFolderNotWritable,
    default_workspace_folder,
    read_workspace_location,
    reload_workspace_folder,
    workspace_folder,
    workspace_location_file,
)
from cdmw.core.atomic_file import atomic_write_text
from cdmw.core.filesystem import filesystem_path, logical_path

ProgressCallback = Callable[[int, int], None]

#: Never carried to another folder: rebuilt, or only good for the run that wrote it.
_LEFT_BEHIND = frozenset({"temp", "cache", "ai-connection.token"})
#: Folders whose files name no other workspace file, or belong to a mod as it was built.
_WITHOUT_OWN_PATHS = frozenset({
    "temp", "cache", "logs", "outputs", "extracts", "original_dds", "staging", "tools", "mod_export_history",
})
#: A saved Mesh Editor project: its paths are relative and its files are checked by hash.
_HASHED_PROJECT_DIRNAME = "mesh_layers"
_MAX_JSON_BYTES = 16 * 1024 * 1024
_FREE_SPACE_MARGIN = 64 * 1024 * 1024
_MOVE = "move"
_COPY = "copy"


class WorkspaceLocationError(ValueError):
    """The folder cannot hold the workspace; the message says why."""


class WorkspaceChangeUnfinished(AppFolderNotWritable):
    """Some files are in each folder, so CDMW must not start until the change goes on."""


# ----- What is set --------------------------------------------------------------------
def _save(data: dict[str, object]) -> None:
    kept = {key: value for key, value in data.items() if value not in ("", None)}
    if not kept:
        workspace_location_file().unlink(missing_ok=True)
        return
    atomic_write_text(workspace_location_file(), json.dumps({"version": 1, **kept}, indent=2, ensure_ascii=False) + "\n")


def _saved() -> dict[str, object]:
    data = dict(read_workspace_location())
    data.pop("version", None)
    return data


def _reason(error: Exception) -> str:
    if isinstance(error, OSError) and error.strerror:
        named = f": {logical_path(error.filename)}" if error.filename else ""
        return f"{error.strerror}{named}"
    return str(error)


def _workspace_in(folder: str) -> Path:
    return Path(folder) / WORKSPACE_DIRNAME if folder else default_workspace_folder()


def _pending(data: dict[str, object]) -> dict[str, object] | None:
    pending = data.get("pending")
    if not isinstance(pending, dict) or not isinstance(pending.get("folder"), str):
        return None
    return pending if not pending["folder"] or Path(pending["folder"]).is_absolute() else None


def _names_to_bring(workspace: Path) -> list[str]:
    try:
        with os.scandir(filesystem_path(workspace)) as entries:
            return sorted(entry.name for entry in entries if entry.name.casefold() not in _LEFT_BEHIND)
    except (FileNotFoundError, NotADirectoryError):
        return []


def _device(path: Path) -> int:
    """The volume ``path`` is on, or would be on once it is made."""

    for candidate in (path, *path.parents):
        try:
            return os.stat(filesystem_path(candidate)).st_dev
        except OSError:
            continue
    return -1


def describe_workspace_location() -> dict[str, object]:
    """The folder in use and the one the next start changes to.

    ``files`` says what that start does with the user's files: ``move`` or ``copy`` them,
    let them ``stay``, or use the ``existing`` ones of the new folder. ``problem`` is why
    this start could not change the folder; ``earlier`` is a folder CDMW no longer uses.
    """

    data = _saved()
    current, default = workspace_folder(), default_workspace_folder()
    pending = _pending(data)
    earlier = str(data.get("earlier") or "")
    report: dict[str, object] = {
        "current": str(current), "default": str(default), "is_default": current == default,
        "next_start": "", "files": "", "problem": str(data.get("problem") or ""),
        "earlier": earlier if earlier and earlier != str(current) and Path(earlier).is_dir() else "",
    }
    if pending is not None:
        target = _workspace_in(str(pending["folder"]))
        report["next_start"] = str(target)
        if pending.get("existing"):
            report["files"] = "existing"
        elif not pending.get("bring"):
            report["files"] = "stay"
        else:
            report["files"] = _MOVE if _device(current) == _device(target) else _COPY
    return report


# ----- Choosing -----------------------------------------------------------------------
def _check_target(folder: Path, target: Path, game_folder: str) -> None:
    from cdmw.domain.output_paths import game_path_reason

    refused = game_path_reason(target, game_folder=game_folder)
    if refused:
        raise WorkspaceLocationError(refused)
    current = workspace_folder()
    if target == current:
        raise WorkspaceLocationError(f"CDMW already keeps its files in {current}.")
    if target.is_relative_to(current) or current.is_relative_to(target):
        raise WorkspaceLocationError(f"Choose a folder outside the current workspace {current}.")
    try:
        folder.mkdir(parents=True, exist_ok=True)
        handle, probe = tempfile.mkstemp(prefix=".cdmw-write-check-", dir=folder)
        os.close(handle)
        os.unlink(probe)
    except OSError as exc:
        raise WorkspaceLocationError(f"CDMW cannot write to {folder}. {_reason(exc)}") from exc


def request_workspace_change(
    folder: Path | str | None, *, bring_files: bool = True, game_folder: str = "",
) -> dict[str, object]:
    """Keep the workspace in ``folder`` from the next start; ``None`` is the CDMW folder.

    The workspace becomes ``folder\\workspace``. One that already holds CDMW files is used as
    it is: two workspaces are never mixed. Raises :class:`WorkspaceLocationError`.
    """

    text = str(folder or "").strip().strip('"')
    if text:
        chosen = Path(text).expanduser()
        if not chosen.is_absolute() or (os.name == "nt" and not chosen.drive):
            raise WorkspaceLocationError(f"Choose a folder with its full path: {text}")
        chosen = chosen.resolve()
        # Picking the workspace folder itself means that one, not a second one inside it.
        if chosen.name.casefold() == WORKSPACE_DIRNAME:
            chosen = chosen.parent
        saved = "" if chosen == app_folder.cdmw_folder() else str(chosen)
    else:
        chosen, saved = app_folder.cdmw_folder(), ""
    target = _workspace_in(saved)
    _check_target(chosen, target, game_folder)
    try:
        existing = bool(_names_to_bring(target))
    except OSError as exc:
        raise WorkspaceLocationError(f"CDMW cannot read {target}. {_reason(exc)}") from exc
    data = _saved()
    data.pop("problem", None)
    data["pending"] = {"folder": saved, "bring": bool(bring_files) and not existing, "existing": existing}
    _save(data)
    return describe_workspace_location()


def cancel_workspace_change() -> dict[str, object]:
    """Stay in the current folder: forget a choice the next start would have applied."""

    data = _saved()
    data.pop("pending", None)
    data.pop("problem", None)
    _save(data)
    return describe_workspace_location()


# ----- Applying it at the start -------------------------------------------------------
def _files_in(folder: Path, *, _seen: frozenset[str] = frozenset()) -> Iterator[tuple[Path, os.stat_result | None]]:
    """Every folder (with None) and file below ``folder``, linked folders included once per branch."""

    real = os.path.realpath(folder)
    if real in _seen:
        return
    yield folder, None
    with os.scandir(folder) as entries:
        for entry in entries:
            if entry.is_dir():
                yield from _files_in(Path(entry.path), _seen=_seen | {real})
                continue
            try:
                details = os.stat(entry.path)
            except FileNotFoundError:
                continue  # A link to nothing has nothing to copy.
            yield Path(entry.path), details


def _same_file(path: Path, expected: os.stat_result) -> bool:
    try:
        found = path.stat()
    except FileNotFoundError:
        return False
    # FAT and exFAT keep times to two seconds.
    return found.st_size == expected.st_size and abs(found.st_mtime - expected.st_mtime) <= 2


def _copy_files(current: Path, target: Path, names: list[str], progress: ProgressCallback) -> None:
    source_root, target_root = filesystem_path(current), filesystem_path(target)
    folders: list[Path] = []
    files: list[tuple[Path, os.stat_result]] = []
    for name in names:
        source = source_root / name
        if source.is_dir():
            for path, details in _files_in(source):
                if details is None:
                    folders.append(path)
                else:
                    files.append((path, details))
        else:
            files.append((source, source.stat()))
    for path in folders:
        (target_root / path.relative_to(source_root)).mkdir(parents=True, exist_ok=True)
    # What an earlier, stopped start already copied stays.
    waiting = [(path, details) for path, details in files
               if not _same_file(target_root / path.relative_to(source_root), details)]
    total = sum(details.st_size for _path, details in waiting)
    free = shutil.disk_usage(target).free
    if total + _FREE_SPACE_MARGIN > free:
        raise WorkspaceLocationError(
            f"{target} has {free / 1024 ** 3:.1f} GB free and the files need {total / 1024 ** 3:.1f} GB."
        )
    done = 0
    for path, details in waiting:
        progress(done, total)
        copied = target_root / path.relative_to(source_root)
        shutil.copy2(path, copied)
        if copied.stat().st_size != path.stat().st_size:
            raise WorkspaceLocationError(f"{logical_path(path)} was not copied completely.")
        done += details.st_size
    progress(total, total)


def _rename(source: Path, target: Path) -> None:
    """Rename, giving a scanner or indexer that briefly holds a file time to let go of it."""

    for attempt in range(5):
        try:
            os.rename(filesystem_path(source), filesystem_path(target))
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.4)


def _exists(path: Path) -> bool:
    return os.path.lexists(filesystem_path(path))


def _move_files(current: Path, target: Path, names: list[str]) -> None:
    for name in names:
        source, moved = current / name, target / name
        if _exists(moved):
            if _exists(source):
                raise WorkspaceLocationError(f"{moved} is already there.")
            continue  # A start that was stopped halfway has already moved it.
        _rename(source, moved)


def _undo(current: Path, target: Path, names: list[str], mode: str) -> None:
    """Put the earlier folder back as it was: moved files return, and only copies are removed."""

    for name in names:
        source, brought = current / name, target / name
        if not _exists(brought):
            continue
        if mode == _MOVE:
            if not _exists(source):
                _rename(brought, source)
        elif _exists(source):
            path = filesystem_path(brought)
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)


def apply_pending_workspace_change(progress: ProgressCallback = lambda _done, _total: None) -> str:
    """Switch to the folder chosen in Settings, before anything of the workspace is open.

    Only the app's own start calls this, once it knows no other CDMW runs. Returns the
    reason when the change failed; CDMW then goes on in the earlier folder. Raises
    :class:`~cdmw.app.app_folder.AppFolderNotWritable` when CDMW must not start.
    """

    data = _saved()
    pending = _pending(data)
    if pending is None:
        # A failed change was shown in Settings for the whole run after it.
        if any([data.pop(key, None) is not None for key in ("pending", "problem")]):
            _save(data)
        _finish(data)
        return ""
    current, target = workspace_folder(), _workspace_in(str(pending["folder"]))
    names: list[str] = []
    mode = ""
    try:
        filesystem_path(target).mkdir(parents=True, exist_ok=True)
        if pending.get("bring"):
            started = pending.get("names")
            if isinstance(started, list):
                names, mode = [str(name) for name in started], str(pending.get("mode"))
            else:
                if _names_to_bring(target):
                    raise WorkspaceLocationError(f"{target} already holds other files.")
                names = _names_to_bring(current)
                mode = _MOVE if _device(current) == _device(target) else _COPY
                # Written before the first file moves, so a stopped start can go on or go back.
                data["pending"] = {**pending, "names": names, "mode": mode}
                _save(data)
            if mode == _MOVE:
                _move_files(current, target, names)
            else:
                _copy_files(current, target, names, progress)
    except (OSError, WorkspaceLocationError) as exc:
        reason = _reason(exc)
        try:
            _undo(current, target, names, mode)
        except OSError as undo_error:
            # The saved list stays, and the next start goes on from it.
            raise WorkspaceChangeUnfinished(target, f"{reason}\n{_reason(undo_error)}") from undo_error
        data.pop("pending", None)
        data["problem"] = reason
        _save(data)
        return reason
    changed = {"folder": pending["folder"], "earlier": str(current)}
    if pending.get("bring"):
        changed["rewrite"] = str(current)
    changed["settings"] = str(current)
    _save(changed)
    reload_workspace_folder()
    app_folder.prepare_process_temp()
    _finish(changed)
    return ""


# ----- Paths that name the earlier folder ---------------------------------------------
def _finish(data: dict[str, object]) -> None:
    """Point saved full paths at the new folder; repeated by the next start if this one stops."""

    if not data.get("rewrite") and not data.get("settings"):
        return
    earlier, workspace = str(data.pop("rewrite", "") or ""), workspace_folder()
    if earlier:
        _rewrite_saved_files(workspace, Path(earlier))
    settings = str(data.pop("settings", "") or "")
    if settings:
        _rewrite_settings(workspace, Path(settings))
    _save(data)


def moved_path(text: str, earlier: Path, workspace: Path) -> str:
    """``text`` below the new workspace when it names a path in the earlier one, else unchanged."""

    old = os.path.normcase(str(earlier)).replace("\\", "/").rstrip("/")
    plain = os.path.normcase(text).replace("\\", "/")
    if plain != old and not plain.startswith(old + "/"):
        return text
    new = str(workspace) + text[len(old):]
    return new.replace("\\", "/") if os.name == "nt" and "\\" not in text else new


def _with_moved_paths(value: object, earlier: Path, workspace: Path) -> object:
    if isinstance(value, str):
        return moved_path(value, earlier, workspace)
    if isinstance(value, list):
        return [_with_moved_paths(item, earlier, workspace) for item in value]
    if isinstance(value, dict):
        return {key: _with_moved_paths(item, earlier, workspace) for key, item in value.items()}
    return value


def _rewrite_saved_files(workspace: Path, earlier: Path) -> None:
    root = filesystem_path(workspace)
    # How the earlier folder looks inside a JSON file; the others need no parsing.
    needles = {json.dumps(text, ensure_ascii=ascii_only)[1:-1].casefold()
               for text in (str(earlier), earlier.as_posix()) for ascii_only in (True, False)}
    for folder, names, files in os.walk(root):
        skipped = _WITHOUT_OWN_PATHS if Path(folder) == root else {_HASHED_PROJECT_DIRNAME}
        names[:] = [name for name in names if name.casefold() not in skipped]
        for name in files:
            if not name.casefold().endswith(".json"):
                continue
            path = Path(folder) / name
            try:
                if path.stat().st_size > _MAX_JSON_BYTES:
                    continue
                text = path.read_text(encoding="utf-8")
                folded = text.casefold()
                if not any(needle in folded for needle in needles):
                    continue
                payload = json.loads(text)
                changed = _with_moved_paths(payload, earlier, workspace)
                if changed != payload:
                    atomic_write_text(logical_path(path), json.dumps(changed, indent=2, ensure_ascii=False))
            except (OSError, ValueError, RecursionError):
                # One unreadable record costs that record's link, not the start.
                continue


def _rewrite_settings(workspace: Path, earlier: Path) -> None:
    from PySide6.QtCore import QSettings

    from cdmw.services.settings_service import resolve_settings_file_path
    from cdmw.services.workspace_layout import SETTINGS_PATH_DEFAULTS

    path = resolve_settings_file_path()
    if not path.is_file():
        return
    settings = QSettings(str(path), QSettings.Format.IniFormat)

    def follow(key: str, text: str) -> str:
        new = moved_path(text, earlier, workspace)
        # The app's own folders follow the workspace; a file the user left behind keeps its path.
        if new == text or key in SETTINGS_PATH_DEFAULTS or _exists(Path(new)) or not _exists(Path(text)):
            return new
        return text

    for key in settings.allKeys():
        value = settings.value(key)
        if isinstance(value, str) and value[:1] in "[{":
            try:
                payload = json.loads(value)
            except ValueError:
                continue
            changed = _with_moved_paths(payload, earlier, workspace)
            if changed != payload:
                settings.setValue(key, json.dumps(changed))
        elif isinstance(value, str) and follow(key, value) != value:
            settings.setValue(key, follow(key, value))
        elif isinstance(value, list) and value and all(isinstance(item, str) for item in value):
            changed = [follow(key, item) for item in value]
            if changed != value:
                settings.setValue(key, changed)
    settings.sync()


__all__ = [
    "WORKSPACE_LOCATION_FILENAME",
    "WorkspaceChangeUnfinished",
    "WorkspaceLocationError",
    "apply_pending_workspace_change",
    "cancel_workspace_change",
    "describe_workspace_location",
    "moved_path",
    "request_workspace_change",
]
