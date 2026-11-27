"""The game's UI files for the UI & HUD Studio: a targeted, read-only archive index.

Only the UI families the studio owns are indexed: ``ui/xml/**`` (stylesheets, HTML,
templates, sprite atlas XML), ``ui/bin__/**`` (`.uibinary` layouts), ``ui/fonts/**``,
``ui/cursor/**`` and ``ui/texture/**`` (atlas DDS files and one cursor). Building the
index parses each package table once and keeps paths and entries; nothing is decoded,
so the 26,000-odd UI DDS files cost only their names. Reads go through the app's
archive reader and a small byte cache.

Run `scan_ui_index` on a worker: it takes a few seconds over the installed game. It
checks `stop_event` between package tables.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable, Mapping, Optional

from cdmw.models import ArchiveEntry

__all__ = [
    "UI_ROOTS",
    "UiHudIndex",
    "UiIndexCancelled",
    "load_ui_strings",
    "normalize",
    "scan_ui_index",
]

UI_ROOTS = ("ui/xml/", "ui/bin__/", "ui/fonts/", "ui/cursor/", "ui/texture/", "gamedata/stringtable/binary__/")
_CACHE_ENTRIES = 96
_CACHE_BYTES = 48 * 1024 * 1024


def _is_indexed_ui_path(path: str) -> bool:
    if not path.startswith(UI_ROOTS):
        return False
    if path.startswith("gamedata/stringtable/binary__/"):
        return path.endswith("/ui.paloc")
    return True


class UiIndexCancelled(RuntimeError):
    """The scan was stopped before it finished."""


def normalize(path: str) -> str:
    return str(path or "").replace("\\", "/").strip().strip("/").lower()


@dataclass
class UiHudIndex:
    root: Path
    entries: Mapping[str, ArchiveEntry]
    read_entry: Optional[Callable[[ArchiveEntry], bytes]] = None
    _cache: "OrderedDict[str, bytes]" = field(default_factory=OrderedDict, repr=False)
    _cache_bytes: int = field(default=0, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    # --- families -----------------------------------------------------------------

    def paths(self, suffix: str, root: str = "") -> tuple[str, ...]:
        suffix = suffix.lower()
        return tuple(sorted(path for path in self.entries if path.endswith(suffix) and path.startswith(root)))

    @property
    def css_paths(self) -> tuple[str, ...]:
        return self.paths(".css", "ui/xml/")

    @property
    def uibinary_paths(self) -> tuple[str, ...]:
        return self.paths(".uibinary", "ui/bin__/")

    @property
    def html_paths(self) -> tuple[str, ...]:
        return tuple(sorted(self.paths(".html", "ui/xml/") + self.paths(".thtml", "ui/xml/")))

    @property
    def atlas_paths(self) -> tuple[str, ...]:
        return self.paths(".xml", "ui/xml/texture/")

    @property
    def font_paths(self) -> tuple[str, ...]:
        return tuple(path for path in self.paths(".ttf", "ui/fonts/") if path.count("/") == 2)

    @property
    def cursor_paths(self) -> tuple[str, ...]:
        return tuple(sorted(path for path in self.entries if path.endswith(".ani")))

    @property
    def ui_paloc_paths(self) -> tuple[str, ...]:
        return self.paths("ui.paloc", "gamedata/stringtable/binary__/")

    def has(self, path: str) -> bool:
        return normalize(path) in self.entries

    def entry(self, path: str) -> Optional[ArchiveEntry]:
        return self.entries.get(normalize(path))

    # --- reading -----------------------------------------------------------------

    def read(self, path: str) -> bytes:
        key = normalize(path)
        with self._lock:
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                return cached
        entry = self.entries.get(key)
        if entry is None:
            raise FileNotFoundError(f"{key} is not in the game archives")
        reader = self.read_entry or _default_reader
        data = bytes(reader(entry))
        with self._lock:
            if len(data) <= _CACHE_BYTES // 4:
                self._cache[key] = data
                self._cache_bytes += len(data)
                while len(self._cache) > _CACHE_ENTRIES or self._cache_bytes > _CACHE_BYTES:
                    _old, dropped = self._cache.popitem(last=False)
                    self._cache_bytes -= len(dropped)
        return data

    def try_read(self, path: str) -> Optional[bytes]:
        try:
            return self.read(path)
        except (FileNotFoundError, OSError, ValueError):
            return None


def _default_reader(entry: ArchiveEntry) -> bytes:
    from cdmw.services.archive_read_service import read_archive_entry_data

    return bytes(read_archive_entry_data(entry)[0])


def _prefer(current: Optional[ArchiveEntry], candidate: ArchiveEntry) -> bool:
    """Whether `candidate` should replace `current` for one path: a DLC copy wins."""

    if current is None:
        return True
    return _in_dlc(candidate) and not _in_dlc(current)


def _in_dlc(entry: ArchiveEntry) -> bool:
    """Whether the entry's package table sits under a ``dlc/`` folder (``dlc/dlc_01/0012/0.pamt``)."""

    return "dlc" in str(entry.pamt_path).replace("\\", "/").lower().split("/")[:-1]


def index_from_entries(root: Path, entries: Iterable[ArchiveEntry],
                       read_entry: Optional[Callable[[ArchiveEntry], bytes]] = None) -> UiHudIndex:
    found: dict[str, ArchiveEntry] = {}
    for entry in entries:
        path = normalize(entry.path)
        if _is_indexed_ui_path(path) and _prefer(found.get(path), entry):
            found[path] = entry
    return UiHudIndex(Path(root), found, read_entry)


def scan_ui_index(
    root: Path | str,
    *,
    stop_event: Optional[threading.Event] = None,
    on_progress: Optional[Callable[[int, int], None]] = None,
) -> UiHudIndex:
    """Walk every package table under `root` and keep the UI entries."""

    from cdmw.core.archive_format import discover_pamt_files, parse_archive_pamt

    root = Path(str(root or "").strip())
    if not str(root) or not root.is_dir():
        raise FileNotFoundError("Set the game folder in Browse Archives first.")
    tables = list(discover_pamt_files(root))
    entries: list[ArchiveEntry] = []
    for number, table in enumerate(tables, 1):
        if stop_event is not None and stop_event.is_set():
            raise UiIndexCancelled("Reading the game's UI files was cancelled.")
        try:
            parsed = parse_archive_pamt(table)
        except Exception:  # noqa: BLE001 - one unreadable package must not hide the rest
            continue
        entries.extend(entry for entry in parsed if _is_indexed_ui_path(normalize(entry.path)))
        if on_progress is not None:
            on_progress(number, len(tables))
    index = index_from_entries(root, entries)
    if not index.css_paths:
        raise FileNotFoundError(f"No UI stylesheets were found under {root}. Is this the game folder?")
    return index


def load_ui_strings(index, language: str = "eng") -> dict[str, str]:
    """Read `<lang>/ui.paloc` (falling back to `eng/ui.paloc`) as `{key: text}`."""

    from cdmw.core.paloc_format import PalocFormatError, parse_paloc

    lang = str(language or "eng").strip().lower() or "eng"
    candidates = [f"gamedata/stringtable/binary__/{lang}/ui.paloc"]
    if lang != "eng":
        candidates.append("gamedata/stringtable/binary__/eng/ui.paloc")
    paloc_paths = getattr(index, "ui_paloc_paths", ()) or ()
    for extra in paloc_paths:
        if extra not in candidates:
            candidates.append(extra)
    for path in candidates:
        if not index.has(path):
            continue
        try:
            table = parse_paloc(index.read(path))
        except (PalocFormatError, OSError, ValueError):
            continue
        return {entry.key: entry.text for entry in table.entries if entry.key}
    return {}


def suffix_of(path: str) -> str:
    return PurePosixPath(normalize(path)).suffix
