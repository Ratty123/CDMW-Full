"""Live Link with Crimson Live Edit: detection, the mailbox, and what the shell shows.

Crimson Live Edit is a separate in-game companion mod (its own project and download). When
its INI says ``LiveLink=1`` it publishes ``status.json`` in a local mailbox folder,
``%LOCALAPPDATA%\\CrimsonLiveEdit\\live-link``; CDMW reads it, writes its own heartbeat
(``cdmw.json``) there and takes the "Open in CDMW" handoffs Live Edit writes. The folder is
outside the game installation, so CDMW's protected game folder rule holds: the single
exception is :func:`apply_ini_update`, which rewrites two keys of ``bin64/CrimsonLiveEdit.ini``
after the user confirms, under the "Live Link Setup" permit.

The wire contract is :mod:`cdmw.domain.live_link.protocol`. Nothing here talks to the game
process: no injection, no network port, no archive or save write. Every function is plain
blocking I/O meant for a worker thread (:mod:`cdmw.workers.live_link_worker`); nothing here
touches Qt widgets.

When Live Edit is not installed, or its INI keeps Live Link off, :func:`probe` only looks
at two files and writes nothing, and CDMW starts no poller.
"""

from __future__ import annotations

import configparser
import json
import os
import re
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from cdmw.domain.live_link import protocol as P

LIVE_EDIT_ASI = "CrimsonLiveEdit.asi"
LIVE_EDIT_INI = "CrimsonLiveEdit.ini"
INI_SECTION = "CrimsonLiveEdit"
LIVE_LINK_KEY = "LiveLink"
CDMW_DIRECTORY_KEY = "CdmwDirectory"
RELEASES_URL = "https://github.com/Ratty123/Crimson-Live-Edit/releases"
#: The folder both sides use; Live Edit resolves it the same way (LOCALAPPDATA first).
MAILBOX_PARTS = ("CrimsonLiveEdit", "live-link")
MAX_HANDOFFS_PER_POLL = 8
MAX_INI_BYTES = 64 * 1024

#: Snapshot states, from least to most connected.
STATES = ("no_game_folder", "not_installed", "disabled", "unreadable", "waiting", "build_mismatch",
          "refused", "fatal", "paused", "lease_held", "busy", "ready")
#: States in which the header chip shows at all: Live Edit is installed.
VISIBLE_STATES = frozenset(STATES) - {"no_game_folder", "not_installed"}
#: States in which Live Edit runs with Live Link on and its status is current.
CONNECTED_STATES = frozenset({"fatal", "paused", "lease_held", "busy", "ready"})


# --- folders ----------------------------------------------------------------------------

def default_mailbox_root() -> Path | None:
    base = os.environ.get("LOCALAPPDATA", "").strip()
    if not base:
        return None
    return Path(base).joinpath(*MAILBOX_PARTS)


def _is_link(path: Path) -> bool:
    try:
        return path.is_symlink() or path.is_junction()
    except OSError:
        return True


def escapes(base: Path, path: Path) -> bool:
    """True when ``path`` is not inside ``base`` or any part from ``base`` down is a link."""

    base_text = os.path.normpath(str(base))
    base_key = os.path.normcase(base_text)
    target_key = os.path.normcase(os.path.normpath(str(path)))
    if target_key != base_key and not target_key.startswith(base_key.rstrip(os.sep) + os.sep):
        return True
    if _is_link(Path(base_text)):
        return True
    at = Path(base_text)
    rest = target_key[len(base_key):].strip(os.sep)
    for part in rest.split(os.sep) if rest else ():
        if part in ("", ".", ".."):
            return True
        at = at / part
        if _is_link(at):
            return True
    return False


def read_bounded(root: Path, path: Path, limit: int) -> bytes | None:
    """A plain file inside ``root`` of at most ``limit`` bytes, or None."""

    if escapes(root, path):
        return None
    try:
        if not path.is_file() or path.stat().st_size > limit:
            return None
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
    except OSError:
        return None
    return data if len(data) <= limit else None


# --- the Live Edit install ----------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class LiveEditInstall:
    game_root: Path
    asi_present: bool
    ini_path: Path
    ini_present: bool
    live_link: bool = False
    cdmw_directory: str = ""
    ini_problem: str = ""

    @property
    def bin64(self) -> Path:
        return self.game_root / "bin64"


def read_ini_values(path: Path) -> dict[str, str]:
    """The ``[CrimsonLiveEdit]`` keys, as Live Edit reads them (UTF-8, case-insensitive keys)."""

    data = path.read_bytes()
    if len(data) > MAX_INI_BYTES:
        raise ValueError(f"{path.name} is unexpectedly large.")
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.read_string(data.decode("utf-8-sig", errors="replace"))
    # Windows reads section names regardless of case; configparser does not.
    for section in parser.sections():
        if section.strip().casefold() == INI_SECTION.casefold():
            return {key.casefold(): value for key, value in parser.items(section)}
    return {}


def _ini_flag(value: str) -> bool:
    # GetPrivateProfileIntW: leading digits, anything else is 0.
    match = re.match(r"\s*([+-]?\d+)", value or "")
    return bool(match) and int(match.group(1)) != 0


def detect_install(game_root: Path | str) -> LiveEditInstall | None:
    """What of Crimson Live Edit sits in this game folder; None without a game folder."""

    text = str(game_root or "").strip()
    if not text:
        return None
    root = Path(text)
    bin64 = root / "bin64"
    ini = bin64 / LIVE_EDIT_INI
    try:
        asi = (bin64 / LIVE_EDIT_ASI).is_file()
        ini_present = ini.is_file()
    except OSError:
        asi = ini_present = False
    values: dict[str, str] = {}
    problem = ""
    if ini_present:
        try:
            values = read_ini_values(ini)
        except (OSError, ValueError, configparser.Error) as exc:
            problem = f"CDMW could not read {LIVE_EDIT_INI}: {exc}"
    return LiveEditInstall(root, asi, ini, ini_present, _ini_flag(values.get(LIVE_LINK_KEY.casefold(), "0")),
                           values.get(CDMW_DIRECTORY_KEY.casefold(), "").strip(), problem)


def installed_build(game_root: Path) -> tuple[str, int] | None:
    """meta/0.paver as hex and the exe's size, as Live Edit and DMM compare them."""

    try:
        from cdmw.services.dmm_runtime_mount import installed_build as dmm_installed_build

        return dmm_installed_build(game_root)
    except OSError:
        return None


# --- the snapshot the shell shows ------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class LiveLinkSnapshot:
    state: str
    message: str
    game_root: str = ""
    install: LiveEditInstall | None = None
    status: Mapping[str, Any] | None = None
    dmm: Mapping[str, Any] = field(default_factory=dict)
    mailbox: str = ""
    checked_unix_ms: int = 0

    @property
    def visible(self) -> bool:
        return self.state in VISIBLE_STATES

    @property
    def connected(self) -> bool:
        return self.state in CONNECTED_STATES and self.status is not None

    @property
    def ready(self) -> bool:
        return self.state == "ready"

    @property
    def token(self) -> str:
        return str((self.status or {}).get("token", ""))

    @property
    def session_epoch(self) -> str:
        return str((self.status or {}).get("session_epoch", ""))

    @property
    def ops(self) -> tuple[str, ...]:
        return tuple((self.status or {}).get("ops", ()))

    @property
    def equipped(self) -> tuple[Mapping[str, Any], ...]:
        return tuple((self.status or {}).get("equipped", ()))

    @property
    def focused(self) -> Mapping[str, Any] | None:
        return (self.status or {}).get("focused")

    @property
    def tweaks(self) -> Mapping[str, Any]:
        return (self.status or {}).get("tweaks", {}) or {}

    @property
    def dmm_mods(self) -> int:
        return len(self.dmm.get("mods", ())) if self.dmm.get("state") == "serving" else 0

    def chip_text(self) -> str:
        label = {
            "disabled": "Off", "unreadable": "Off", "waiting": "Waiting", "build_mismatch": "Build Mismatch",
            "refused": "Error", "fatal": "Stopped", "paused": "Paused", "lease_held": "Busy", "busy": "Busy",
            "ready": "Ready",
        }.get(self.state, "Off")
        text = f"Live Link: {label}"
        if self.dmm_mods:
            text += f" · DMM: {self.dmm_mods} mods"
        return text

    def health(self) -> str:
        """The shell chip's ``healthState`` property."""

        if self.state == "ready":
            return "healthy"
        if self.state in {"busy", "lease_held", "paused", "waiting"}:
            return "building"
        if self.state in {"build_mismatch", "refused", "fatal"}:
            return "unhealthy"
        return "unknown"


@dataclass(frozen=True, slots=True)
class LiveLinkRequest:
    """Immutable input of one probe or poll, captured on the UI thread."""

    game_root: str
    mailbox_root: str = ""
    app_version: str = ""

    def mailbox(self) -> Path | None:
        return Path(self.mailbox_root) if self.mailbox_root else default_mailbox_root()


def _now_ms() -> int:
    return int(time.time() * 1000)


def _dmm_summary(game_root: str) -> dict[str, Any]:
    try:
        from cdmw.services.dmm_runtime_mount import describe_mount

        return dict(describe_mount(game_root))
    except Exception as exc:  # A DMM manifest CDMW cannot read never blocks Live Link.
        return {"state": "unreadable", "message": str(exc), "mods": []}


def probe(request: LiveLinkRequest, *, now_ms: int | None = None) -> LiveLinkSnapshot:
    """Read-only: what is installed, whether Live Link is on, and Live Edit's current status."""

    now = _now_ms() if now_ms is None else now_ms
    install = detect_install(request.game_root)
    if install is None:
        return LiveLinkSnapshot("no_game_folder", "Choose the game folder first.", checked_unix_ms=now)
    base = dict(game_root=str(install.game_root), install=install, checked_unix_ms=now)
    if not install.asi_present:
        return LiveLinkSnapshot("not_installed", "Crimson Live Edit is not installed in this game folder.", **base)
    dmm = _dmm_summary(request.game_root)
    base["dmm"] = dmm
    if install.ini_problem:
        return LiveLinkSnapshot("unreadable", install.ini_problem, **base)
    if not install.live_link:
        return LiveLinkSnapshot("disabled", "Live Link is off in Crimson Live Edit's settings (LiveLink=0).", **base)
    root = request.mailbox()
    if root is None:
        return LiveLinkSnapshot("unreadable", "Windows names no local application data folder for Live Link.", **base)
    base["mailbox"] = str(root)
    if root.exists() and escapes(root.parent, root):
        return LiveLinkSnapshot("refused", "Live Link's folder is a link; CDMW does not use it.", **base)
    raw = read_bounded(root, root / "status.json", P.MAX_BYTES["status"])
    if raw is None:
        return LiveLinkSnapshot("waiting", "Live Link is on. Start the game with Crimson Live Edit to connect.", **base)
    verdict = P.validate("status", raw, P.Context(now_unix_ms=now))
    if verdict.code == "stale":
        return LiveLinkSnapshot("waiting", "Crimson Live Edit is not running (its status is old).", **base)
    if not verdict.ok:
        return LiveLinkSnapshot("refused", f"Live Edit's status was refused: {verdict.message}", **base)
    status = verdict.document
    build = installed_build(install.game_root)
    if build is not None and (status["build"]["paver"] != build[0] or status["build"]["exe_size"] != build[1]):
        return LiveLinkSnapshot("build_mismatch", "Live Edit runs another game build than CDMW's game folder holds.",
                                status=status, **base)
    state = status["state"]
    if state["fatal"]:
        kind = "fatal"
    elif state["paused"]:
        kind = "paused"
    elif state["lease_held"]:
        kind = "lease_held"
    elif state["busy"] or not state["ready"]:
        kind = "busy"
    else:
        kind = "ready"
    message = state["reason"] or {"ready": "Connected to Crimson Live Edit.", "busy": "Crimson Live Edit is busy.",
                                   "paused": "Crimson Live Edit is paused.", "lease_held": "Another mod holds equipment.",
                                   "fatal": "Crimson Live Edit stopped; restart the game."}[kind]
    return LiveLinkSnapshot(kind, message, status=status, **base)


# --- CDMW's side of the mailbox ---------------------------------------------------------------

def client_document(app_version: str, *, now_ms: int | None = None) -> dict[str, Any]:
    return {"format": P.FORMAT, "kind": "client", "pid": os.getpid(), "written_unix_ms": _now_ms() if now_ms is None else now_ms,
            "app": "CDMW", "app_version": str(app_version)[:64], "accepts_handoff": True}


def write_heartbeat(root: Path, app_version: str) -> bool:
    """CDMW's ``cdmw.json``. Only called while Live Edit's status is current and opted in."""

    from cdmw.core.atomic_file import atomic_write_bytes

    target = root / "cdmw.json"
    if escapes(root, target) or not root.is_dir():
        return False
    try:
        atomic_write_bytes(target, P.dumps(client_document(app_version)), durable=False)
    except OSError:
        return False
    return True


def take_handoffs(root: Path, snapshot: LiveLinkSnapshot, *, now_ms: int | None = None) -> tuple[list[dict], list[str]]:
    """Validated "Open in CDMW" handoffs of this session, and why others were dropped.

    Every handoff file read is removed: a handoff is acted on at most once.
    """

    folder = root / "handoff"
    taken: list[dict] = []
    dropped: list[str] = []
    if not snapshot.connected or escapes(root, folder) or not folder.is_dir():
        return taken, dropped
    context = P.Context(now_unix_ms=_now_ms() if now_ms is None else now_ms, token=snapshot.token,
                        session_epoch=snapshot.session_epoch)
    try:
        names = sorted(entry.name for entry in os.scandir(folder) if entry.name.endswith(".json"))
    except OSError:
        return taken, dropped
    for name in names[:MAX_HANDOFFS_PER_POLL]:
        path = folder / name
        raw = read_bounded(root, path, P.MAX_BYTES["handoff"])
        try:
            path.unlink()
        except OSError:
            pass
        if raw is None:
            dropped.append(f"{name}: not a plain file")
            continue
        verdict = P.validate("handoff", raw, context)
        if verdict.ok:
            taken.append(dict(verdict.document))
        else:
            dropped.append(f"{name}: {verdict.message}")
    return taken, dropped


class LiveLinkSession:
    """One poller's state across polls: the heartbeat and the handoffs. Worker-thread only."""

    def __init__(self) -> None:
        self.heartbeats = 0

    def poll(self, request: LiveLinkRequest, *, now_ms: int | None = None) -> tuple[LiveLinkSnapshot, list[dict], list[str]]:
        snapshot = probe(request, now_ms=now_ms)
        handoffs: list[dict] = []
        dropped: list[str] = []
        root = request.mailbox()
        if snapshot.connected and root is not None:
            if write_heartbeat(root, request.app_version):
                self.heartbeats += 1
            handoffs, dropped = take_handoffs(root, snapshot, now_ms=now_ms)
        return snapshot, handoffs, dropped


# --- Setup: the two INI keys -----------------------------------------------------------------

def helper_cdmw_directory() -> Path | None:
    """This CDMW's folder when Live Edit's helpers can run from it (a source copy with .venv).

    Live Edit runs its Python helpers with ``<CdmwDirectory>\\.venv\\Scripts\\python.exe``; a
    packaged CDMW has no such Python, so Setup leaves ``CdmwDirectory`` as it is for one.
    """

    from cdmw.app.app_folder import default_app_folder

    folder = default_app_folder()
    try:
        return folder if (folder / ".venv" / "Scripts" / "python.exe").is_file() else None
    except OSError:
        return None


@dataclass(frozen=True, slots=True)
class IniUpdate:
    path: Path
    original: bytes
    updated: bytes
    changes: tuple[str, ...]

    @property
    def changed(self) -> bool:
        return self.original != self.updated


def _set_key(lines: list[str], key: str, value: str) -> tuple[list[str], str]:
    """Replace or add ``key`` in the [CrimsonLiveEdit] section; returns the lines and a change note."""

    section_start = section_end = None
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if section_start is not None and section_end is None:
                section_end = index
            if stripped[1:-1].strip().casefold() == INI_SECTION.casefold():
                section_start, section_end = index, None
    if section_start is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines.extend([f"[{INI_SECTION}]", f"{key}={value}"])
        return lines, f"{key}={value} (new section)"
    end = len(lines) if section_end is None else section_end
    for index in range(section_start + 1, end):
        name, sep, current = lines[index].partition("=")
        if sep and not name.strip().startswith((";", "#")) and name.strip().casefold() == key.casefold():
            if current.strip() == value:
                return lines, ""
            lines[index] = f"{name.rstrip()}={value}"
            return lines, f"{key}: {current.strip() or '(empty)'} -> {value}"
    insert = end
    while insert > section_start + 1 and not lines[insert - 1].strip():
        insert -= 1
    lines.insert(insert, f"{key}={value}")
    return lines, f"{key}={value} (added)"


def plan_ini_update(install: LiveEditInstall, *, live_link: bool, cdmw_directory: Path | None) -> IniUpdate:
    """The INI with ``LiveLink`` (and, when given, ``CdmwDirectory``) set; nothing written."""

    if not install.ini_present:
        raise FileNotFoundError(f"{install.ini_path} does not exist; install Crimson Live Edit first.")
    original = install.ini_path.read_bytes()
    if len(original) > MAX_INI_BYTES:
        raise ValueError(f"{install.ini_path.name} is unexpectedly large.")
    bom = original.startswith(b"\xef\xbb\xbf")
    text = original[3:].decode("utf-8") if bom else original.decode("utf-8")
    newline = "\r\n" if "\r\n" in text else "\n"
    trailing = text.endswith(("\n", "\r\n"))
    lines = text.splitlines()
    changes = []
    lines, note = _set_key(lines, LIVE_LINK_KEY, "1" if live_link else "0")
    if note:
        changes.append(note)
    if cdmw_directory is not None:
        lines, note = _set_key(lines, CDMW_DIRECTORY_KEY, str(cdmw_directory))
        if note:
            changes.append(note)
    updated_text = newline.join(lines) + (newline if trailing or not text else "")
    updated = (b"\xef\xbb\xbf" if bom else b"") + updated_text.encode("utf-8")
    return IniUpdate(install.ini_path, original, updated, tuple(changes))


def apply_ini_update(update: IniUpdate, *, backup_folder: Path) -> Path | None:
    """Write a confirmed :class:`IniUpdate`; the original goes to ``backup_folder`` first.

    Refuses when the file changed since it was planned. Returns the backup's path, or None
    when nothing needed writing.
    """

    from cdmw.core.atomic_file import atomic_write_bytes
    from cdmw.core.protected_roots import game_folder_write_permit

    if not update.changed:
        return None
    if update.path.name != LIVE_EDIT_INI or update.path.parent.name.casefold() != "bin64" or _is_link(update.path):
        raise PermissionError("Live Link Setup writes only bin64\\CrimsonLiveEdit.ini.")
    if update.path.read_bytes() != update.original:
        raise RuntimeError(f"{update.path.name} changed since Setup read it; check again before writing.")
    backup_folder.mkdir(parents=True, exist_ok=True)
    backup = backup_folder / f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}-{LIVE_EDIT_INI}"
    atomic_write_bytes(backup, update.original)
    with game_folder_write_permit("Live Link Setup"):
        atomic_write_bytes(update.path, update.updated)
    return backup


def ini_backup_folder() -> Path:
    from cdmw.app.app_folder import workspace_folder

    return workspace_folder() / "live-link" / "ini-backups"


# --- previews: CDMW -> game ---------------------------------------------------------------------

#: How long CDMW waits for Live Edit's answer. A command that is not answered in time is
#: reported as unknown and never sent again: Live Edit may still act on it once.
ANSWER_TIMEOUT_S = {"import": 60.0, "effect_apply": 60.0, "speed_live": 60.0}
DEFAULT_ANSWER_TIMEOUT_S = 15.0
STAGING_MAX_AGE_S = 3600.0
PREVIEW_MOD_ID = "cdmw-live-preview"


@dataclass(frozen=True, slots=True)
class PreviewSpec:
    """One preview, captured on the UI thread; :attr:`prepare` runs on the worker.

    ``prepare(work_folder, stop_event)`` returns the files to stage as (name, bytes or
    path): for ``stage="model"`` one model file (name is its file name), for
    ``stage="mod"`` game-relative paths that go under ``files/`` beside a manifest.json, the
    loose-mod layout Live Edit's import reads. ``stage=""`` stages nothing (material,
    placement, draw, stow, clear, ...).
    """

    op: str
    args: Mapping[str, Any] = field(default_factory=dict)
    label: str = ""
    source_hash: str = ""
    stage: str = ""
    prepare: Any = None


@dataclass(frozen=True, slots=True)
class PreviewOutcome:
    code: str
    reason: str
    command_id: str = ""
    timed_out: bool = False
    #: The staged file the command named (manifest.json of a mod, or a model), when it staged one.
    staged_path: str = ""

    @property
    def accepted(self) -> bool:
        return self.code == "ok"


def estimated_tick(snapshot: LiveLinkSnapshot, now_ms: int | None = None) -> int:
    """Live Edit's GetTickCount64 now, from its last heartbeat."""

    status = snapshot.status or {}
    now = _now_ms() if now_ms is None else now_ms
    return int(status.get("tick", 0)) + max(0, now - int(status.get("written_unix_ms", now)))


def _raise_if_stopped(stop_event) -> None:
    if stop_event is not None and stop_event.is_set():
        from cdmw.domain.cancellation import RunCancelled

        raise RunCancelled("The preview was cancelled before it was sent.")


def prune_staging(root: Path, *, keep: Iterable[str] = (), max_age_s: float = STAGING_MAX_AGE_S) -> None:
    """Remove CDMW's own staged previews older than ``max_age_s`` (never through a link)."""

    import shutil

    folder = root / "staging"
    if escapes(root, folder) or not folder.is_dir():
        return
    keep = set(keep)
    cutoff = time.time() - max_age_s
    for entry in os.scandir(folder):
        if entry.name in keep or not re.fullmatch(r"[0-9a-f]{32}", entry.name):
            continue
        path = Path(entry.path)
        try:
            if entry.is_dir(follow_symlinks=False) and not _is_link(path) and entry.stat(follow_symlinks=False).st_mtime < cutoff:
                shutil.rmtree(path, ignore_errors=True)
        except OSError:
            continue


def _safe_relative(name: str) -> Path:
    parts = [part for part in str(name).replace("\\", "/").split("/") if part]
    if not parts or any(part in (".", "..") or ":" in part for part in parts):
        raise ValueError(f"{name!r} is not a relative file path.")
    return Path(*parts)


def stage_payload(root: Path, spec: PreviewSpec, *, stop_event=None, work_folder: Path | None = None) -> str:
    """Write the preview's files under ``staging/<id>/``; returns the path the command names."""

    import shutil
    import tempfile

    if spec.stage not in ("model", "mod"):
        raise ValueError("This preview stages no file.")
    if not callable(spec.prepare):
        raise ValueError("The preview has nothing to stage.")
    from cdmw.core.protected_roots import check_writable

    staging = root / "staging"
    check_writable(staging)  # Outside every game folder by construction; this keeps it so.
    staging.mkdir(parents=True, exist_ok=True)
    if escapes(root, staging):
        raise PermissionError("Live Link's staging folder is a link; CDMW does not write through it.")
    identifier = secrets.token_hex(16)
    prune_staging(root, keep=(identifier,))
    target = staging / identifier
    with tempfile.TemporaryDirectory(prefix="live-link-", dir=work_folder) as work:
        files = list(spec.prepare(Path(work), stop_event) or ())
        _raise_if_stopped(stop_event)
        if not files:
            raise ValueError("The preview produced no file.")
        if spec.stage == "model":
            if len(files) != 1:
                raise ValueError("A model preview stages exactly one file.")
            written = [(_safe_relative(Path(str(files[0][0])).name), files[0][1])]
        else:
            written = [(Path("files") / _safe_relative(name), data) for name, data in files]
        # The path the command names must fit the game's 150 plain-ASCII characters; checked
        # before anything is written, so a refused preview leaves nothing behind.
        named = target / ("manifest.json" if spec.stage == "mod" else written[0][0])
        problem = P.resource_path_problem(str(named), str(staging))
        if problem:
            raise ValueError(problem + " Move CDMW's local app data to a shorter plain-ASCII folder, or shorten the file name.")
        partial = staging / f".{identifier}.partial"
        partial.mkdir()
        try:
            for relative, data in written:
                _raise_if_stopped(stop_event)
                destination = partial / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                if isinstance(data, (bytes, bytearray)):
                    destination.write_bytes(bytes(data))
                else:
                    shutil.copyfile(Path(data), destination)
            if spec.stage == "mod":
                manifest = {"id": PREVIEW_MOD_ID, "title": spec.label or "CDMW live preview", "author": "CDMW",
                            "version": "preview", "files_dir": "files"}
                (partial / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            # Published whole: Live Edit never sees a half-written preview.
            os.replace(partial, target)
        except BaseException:
            shutil.rmtree(partial, ignore_errors=True)
            raise
    return str(named)


def build_command(snapshot: LiveLinkSnapshot, op: str, args: Mapping[str, Any], *, source_hash: str = "",
                  now_ms: int | None = None) -> dict[str, Any]:
    status = snapshot.status or {}
    build = status.get("build", {})
    return {"format": P.FORMAT, "kind": "command", "id": secrets.token_hex(16), "token": snapshot.token,
            "session_epoch": snapshot.session_epoch, "op": op,
            "deadline_tick": estimated_tick(snapshot, now_ms) + P.COMMAND_DEADLINE_MS, "source_hash": source_hash,
            "build": {"paver": build.get("paver", ""), "exe_size": build.get("exe_size", 0)}, "args": dict(args)}


def submit_command(root: Path, command: Mapping[str, Any]) -> Path:
    """inbox/<id>.json, written as .pending and renamed, so Live Edit reads it whole or not at all."""

    from cdmw.core.protected_roots import check_writable

    inbox = root / "inbox"
    check_writable(inbox)
    inbox.mkdir(parents=True, exist_ok=True)
    if escapes(root, inbox):
        raise PermissionError("Live Link's inbox is a link; CDMW does not write through it.")
    identifier = str(command["id"])
    pending = inbox / f"{identifier}.pending"
    target = inbox / f"{identifier}.json"
    with open(pending, "xb") as stream:
        stream.write(P.dumps(command))
    os.replace(pending, target)
    return target


def await_response(root: Path, command_id: str, token: str, *, timeout_s: float, stop_event=None,
                   poll_s: float = 0.05) -> dict | None:
    """Live Edit's answer, or None on timeout or when ``stop_event`` is set. Never resends."""

    path = root / "responses" / f"{command_id}.json"
    deadline = time.monotonic() + timeout_s
    while True:
        raw = read_bounded(root, path, P.MAX_BYTES["response"])
        if raw is not None:
            verdict = P.validate("response", raw, P.Context(token=token, id=command_id))
            if verdict.ok:
                return dict(verdict.document)
            return {"code": "failed", "accepted": False, "reason": f"Live Edit's answer was refused: {verdict.message}"}
        if time.monotonic() >= deadline or (stop_event is not None and stop_event.is_set()):
            return None
        time.sleep(poll_s)


def run_preview(request: LiveLinkRequest, snapshot: LiveLinkSnapshot, spec: PreviewSpec, *, stop_event=None,
                log=None, timeout_s: float | None = None) -> PreviewOutcome:
    """Stage, send once, wait for the answer. Blocking: for a worker thread."""

    report = log or (lambda _message: None)
    if not snapshot.connected:
        return PreviewOutcome("not_ready", "Crimson Live Edit is not connected over Live Link.")
    if spec.op not in snapshot.ops:
        return PreviewOutcome("not_ready", f"Crimson Live Edit does not take {spec.op} previews right now.")
    root = request.mailbox()
    if root is None:
        return PreviewOutcome("failed", "Windows names no local application data folder for Live Link.")
    args = dict(spec.args)
    if spec.stage:
        report("Staging the preview files...")
        args["path"] = stage_payload(root, spec, stop_event=stop_event)
        args["kind"] = spec.stage
    _raise_if_stopped(stop_event)
    command = build_command(snapshot, spec.op, args, source_hash=spec.source_hash)
    verdict = P.check("command", command, P.Context(token=snapshot.token, session_epoch=snapshot.session_epoch,
                                                     staging_root=str(root / "staging")))
    if not verdict.ok:
        return PreviewOutcome(verdict.code, verdict.message)
    submit_command(root, command)
    report(f"Sent to Crimson Live Edit ({spec.op}); waiting for its answer...")
    wait = timeout_s if timeout_s is not None else ANSWER_TIMEOUT_S.get(spec.op, DEFAULT_ANSWER_TIMEOUT_S)
    answer = await_response(root, command["id"], snapshot.token, timeout_s=wait, stop_event=stop_event)
    if answer is None:
        return PreviewOutcome("unknown", "Crimson Live Edit has not answered. It may still apply the preview once; "
                                         "CDMW does not send it again.", command["id"], timed_out=True,
                              staged_path=str(args.get("path", "")))
    return PreviewOutcome(str(answer.get("code", "failed")), str(answer.get("reason", "")), command["id"],
                          staged_path=str(args.get("path", "")) if spec.stage else "")


# --- items for "Pick from Game" ---------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class GameItem:
    """One item Live Edit reports, as CDMW's studios take it."""

    slot: str
    item_key: str
    name: str
    archive_path: str
    source_hash: str = ""
    focused: bool = False

    @property
    def label(self) -> str:
        name = self.name or (f"Item {self.item_key}" if self.item_key else "Unnamed item")
        return f"{name} ({self.slot})" if self.slot else name

    @classmethod
    def from_document(cls, document: Mapping[str, Any], *, focused: bool = False) -> "GameItem":
        return cls(str(document.get("slot", "")), str(document.get("item_key", "")), str(document.get("name", "")),
                   str(document.get("archive_path", "")), str(document.get("source_hash", "")), focused)


def game_items(snapshot: LiveLinkSnapshot) -> tuple[GameItem, ...]:
    """The focused item first, then the equipped ones (each once)."""

    items: list[GameItem] = []
    focused = snapshot.focused
    if focused:
        items.append(GameItem.from_document(focused, focused=True))
    for document in snapshot.equipped:
        item = GameItem.from_document(document)
        if any(existing.item_key == item.item_key and existing.slot == item.slot and item.item_key for existing in items):
            continue
        items.append(item)
    return tuple(items)


__all__ = [
    "ANSWER_TIMEOUT_S", "PreviewOutcome", "PreviewSpec", "await_response", "build_command", "estimated_tick",
    "prune_staging", "run_preview", "stage_payload", "submit_command",
    "CDMW_DIRECTORY_KEY", "CONNECTED_STATES", "GameItem", "IniUpdate", "LIVE_EDIT_ASI", "LIVE_EDIT_INI", "LIVE_LINK_KEY",
    "LiveEditInstall", "LiveLinkRequest", "LiveLinkSession", "LiveLinkSnapshot", "RELEASES_URL", "STATES",
    "VISIBLE_STATES", "apply_ini_update", "client_document", "default_mailbox_root", "detect_install", "escapes",
    "game_items", "helper_cdmw_directory", "ini_backup_folder", "installed_build", "plan_ini_update", "probe",
    "read_bounded", "read_ini_values", "take_handoffs", "write_heartbeat",
]
