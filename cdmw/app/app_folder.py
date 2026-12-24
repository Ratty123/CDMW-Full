"""Where CDMW keeps what it writes: one folder per copy of the app.

Everything CDMW writes derives from :func:`cdmw_folder`: the settings file,
``workspace`` and ``workspace\\temp``. The user may keep ``workspace`` in another
folder (Settings > Paths); :func:`workspace_folder` follows that choice, and the
settings stay in the CDMW folder. :func:`cdmw_folder` resolves, in order:

1. ``CDMW_PROFILE_DIR``, a private profile for tests, timing harnesses and the
   automation bridge. A normal launch never sets it.
2. ``CDMW_APP_FOLDER``, the folder a launcher passes when the executable runs
   from somewhere else (the single-file start).
3. The executable's folder in a packaged build, the repository root when run
   from source.

The answer is read once per process. This module imports the standard
library only, so the entry script can call :func:`prepare_process_temp`
before anything else is imported.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

PROFILE_DIR_ENV = "CDMW_PROFILE_DIR"
APP_FOLDER_ENV = "CDMW_APP_FOLDER"
# The temp folder the first CDMW process of a run started with. A few paths
# must be agreed with a program CDMW does not start (the virtual loader's
# installation lock, checked inside the game), so they stay there.
SYSTEM_TEMP_ENV = "CDMW_SYSTEM_TEMP"
WORKSPACE_DIRNAME = "workspace"
TEMP_DIRNAME = "temp"
# The folder chosen in Settings > Paths for the workspace. It has its own file beside the
# settings: every process reads it before Qt exists, and a settings export never carries
# one computer's folder to another. cdmw.services.workspace_location writes it.
WORKSPACE_LOCATION_FILENAME = "workspace_location.json"

_folder: Path | None = None
# (the CDMW folder it was read for, the workspace)
_workspace: tuple[Path, Path] | None = None


class AppFolderNotWritable(RuntimeError):
    """The CDMW folder cannot hold the app's files."""

    def __init__(self, folder: Path, reason: str) -> None:
        super().__init__(f"CDMW cannot write to its folder {folder}: {reason}")
        self.folder = folder
        self.reason = reason


class AppFolderInsideGame(AppFolderNotWritable):
    """The CDMW folder is inside a Crimson Desert installation, where CDMW never writes."""

    def __init__(self, folder: Path, game_folder: Path) -> None:
        super().__init__(folder, f"it is inside the game folder {game_folder}")
        self.game_folder = game_folder


class WorkspaceFolderUnavailable(AppFolderNotWritable):
    """The workspace folder chosen in Settings cannot be used now."""


# The rule cdmw.core.protected_roots.installation_holding applies, repeated here so this
# module keeps to the standard library: meta/0.papgt with the game's executable (in bin64
# or the root) or its shipped first archive group. meta/0.papgt alone also marks an
# archive-style mod.
_GAME_INDEX = ("meta", "0.papgt")
_INSTALLATION_MARKS = (("bin64", "CrimsonDesert.exe"), ("CrimsonDesert.exe",), ("0000", "0.pamt"))


def game_installation_holding(folder: Path) -> Path | None:
    """The game installation ``folder`` lies in, or None."""

    for candidate in (folder, *folder.parents):
        try:
            if (candidate.joinpath(*_GAME_INDEX).is_file()
                    and any(candidate.joinpath(*mark).is_file() for mark in _INSTALLATION_MARKS)):
                return candidate
        except OSError:
            continue
    return None


def default_app_folder() -> Path:
    """The executable's folder, or the repository root from source."""

    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def profile_override() -> Path | None:
    """The private profile folder this process runs in, if any."""

    text = os.environ.get(PROFILE_DIR_ENV, "").strip()
    return Path(text).expanduser().resolve() if text else None


def cdmw_folder() -> Path:
    """The folder that holds this copy's settings, workspace and temp files."""

    global _folder
    if _folder is None:
        override = profile_override()
        if override is not None:
            _folder = override
        else:
            launcher = os.environ.get(APP_FOLDER_ENV, "").strip()
            _folder = Path(launcher).expanduser().resolve() if launcher else default_app_folder()
    return _folder


def default_workspace_folder() -> Path:
    """The workspace beside the settings, used unless the user chose another folder."""

    return cdmw_folder() / WORKSPACE_DIRNAME


def workspace_location_file() -> Path:
    return cdmw_folder() / WORKSPACE_LOCATION_FILENAME


def read_workspace_location() -> dict[str, object]:
    """The saved workspace choice, empty when there is none.

    A file that cannot be read raises :class:`WorkspaceFolderUnavailable`: falling back to
    the CDMW folder would open an empty workspace and hide the user's drafts.
    """

    path = workspace_location_file()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise WorkspaceFolderUnavailable(path, f"the saved choice cannot be read: {exc}") from exc
    folder = data.get("folder", "") if isinstance(data, dict) else None
    if not isinstance(folder, str) or (folder and not Path(folder).is_absolute()):
        raise WorkspaceFolderUnavailable(path, "the saved choice names no folder")
    return data


def workspace_folder() -> Path:
    """The folder for drafts, extracted files, caches and logs.

    The saved choice is read once: a new one takes effect at the next start.
    """

    global _workspace
    home = cdmw_folder()
    if _workspace is None or _workspace[0] != home:
        chosen = str(read_workspace_location().get("folder") or "")
        _workspace = (home, Path(chosen) / WORKSPACE_DIRNAME if chosen else home / WORKSPACE_DIRNAME)
    return _workspace[1]


def reload_workspace_folder() -> Path:
    """Read the saved choice again: the start that applies it, and a process that outlives one."""

    global _workspace
    _workspace = None
    return workspace_folder()


def workspace_temp_folder() -> Path:
    return workspace_folder() / TEMP_DIRNAME


def system_temp_dir() -> Path:
    """The temp folder the run started with, before CDMW moved its own."""

    text = os.environ.get(SYSTEM_TEMP_ENV, "").strip()
    return Path(text) if text else Path(tempfile.gettempdir())


def profile_scope() -> str:
    """A short stable name for the profile override, for process-wide names."""

    override = profile_override()
    if override is None:
        return ""
    return "profile-" + hashlib.sha256(str(override).casefold().encode("utf-8")).hexdigest()[:16]


def prepare_process_temp() -> Path:
    """Point this process and its children at ``workspace\\temp``.

    Sets :data:`tempfile.tempdir` and the ``TMP``, ``TEMP`` and ``TMPDIR``
    variables, which child processes inherit, and records the temp folder the
    run started with. Raises :class:`AppFolderNotWritable` instead of falling
    back to the system's temp folder, and :class:`AppFolderInsideGame` (a kind of it)
    when the CDMW folder is inside a game installation. A workspace folder the user chose
    must be there: a missing one is an unplugged drive or a deleted folder, never a reason
    to start over with an empty workspace (:class:`WorkspaceFolderUnavailable`).
    """

    # CDMW never writes into the game folder (decision 46), so a copy unpacked inside it
    # cannot keep its own files; say so before anything is created.
    game = game_installation_holding(cdmw_folder())
    if game is not None:
        raise AppFolderInsideGame(cdmw_folder(), game)
    workspace = workspace_folder()
    chosen = workspace != default_workspace_folder()
    if chosen:
        game = game_installation_holding(workspace)
        if game is not None:
            raise WorkspaceFolderUnavailable(workspace, f"it is inside the game folder {game}")
        if not workspace.is_dir():
            raise WorkspaceFolderUnavailable(workspace, "the folder is not there")
    os.environ.setdefault(SYSTEM_TEMP_ENV, tempfile.gettempdir())
    target = workspace_temp_folder()
    try:
        target.mkdir(parents=True, exist_ok=True)
        probe = target / f".write-check-{os.getpid()}"
        probe.write_bytes(b"")
        probe.unlink()
    except OSError as exc:
        reason = exc.strerror or str(exc)
        if chosen:
            raise WorkspaceFolderUnavailable(workspace, reason) from exc
        raise AppFolderNotWritable(cdmw_folder(), reason) from exc
    text = str(target)
    for name in ("TMP", "TEMP", "TMPDIR"):
        os.environ[name] = text
    tempfile.tempdir = text
    return target


def report_unwritable_folder(error: AppFolderNotWritable) -> None:
    """Say plainly why CDMW cannot use its folder; there is no Qt yet.

    English only, like every message before Qt starts.
    """

    if isinstance(error, AppFolderInsideGame):
        message = (
            "CDMW is inside the game folder.\n\n"
            f"{error.folder}\n\n"
            f"is inside the Crimson Desert installation at {error.game_folder}. CDMW never writes into the "
            "game folder, so it cannot keep its settings, workspace and temporary files there.\n\n"
            "Move the CDMW folder outside the game, for example into your user folder or onto another drive, "
            "and start CDMW again. Nothing in the game folder was changed."
        )
    elif isinstance(error, WorkspaceFolderUnavailable):
        message = (
            "CDMW cannot use the workspace folder chosen in Settings.\n\n"
            f"{error.folder}\n\nReason: {error.reason}. If the folder is on another drive, connect that drive "
            "and start CDMW again.\n\n"
            "To use the folder next to CDMW.exe again, delete this file and start CDMW:\n\n"
            f"{workspace_location_file()}\n\nNo files were changed."
        )
    else:
        message = (
            f"Crimson Desert Mod Workbench keeps its settings, workspace and temporary files in its own folder:\n\n"
            f"{error.folder}\n\nThat folder cannot be written to ({error.reason}). "
            "Move CDMW to a folder you can write to, for example one in your user folder, and start it again."
        )
    show_startup_message(message)


def show_startup_message(message: str) -> None:
    """Show a plain message before Qt exists: standard error, and a box on Windows."""

    try:
        sys.stderr.write(message + "\n")
    except Exception:
        pass
    if os.name == "nt" and not os.environ.get("CDMW_NO_DIALOGS"):
        try:
            import ctypes

            # An error box in front of the start-up splash.
            ctypes.windll.user32.MessageBoxW(None, message, "Crimson Desert Mod Workbench", 0x50010)
        except Exception:
            pass


def _reset_for_tests() -> None:
    global _folder, _workspace
    _folder = None
    _workspace = None
