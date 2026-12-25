"""Every line of text in the game, as something a translator can work through.

`.paloc` is decoded and writable (`cdmw/core/paloc_format.py`), but a table of 187,521
strings is not a tool. This module is the part that makes it one: pick a language, find
the lines you mean, edit them against a reference language, and export the result as a
mod.

Three decisions come from the shape of the data.

**One language in memory, plus one reference.** The fourteen tables are 16-25 MB each.
Loading all of them to offer a language picker would cost 250 MB and several seconds for
a feature nobody uses all at once. One working language and one optional reference is
what a translator actually needs on screen.

**Search is a scan, not an index.** 187,521 rows filter in well under a tenth of a second
by plain substring, which is faster than a keystroke. An index would need building,
invalidating on every edit, and keeping correct; it would buy nothing a person could
perceive.

**Edits are held apart from the table.** A translation pass touches a handful of lines
out of 187,521, so the edits live in their own small mapping and are applied to the
document only when exporting. That keeps "what have I changed" answerable and Reset free.
"""

from __future__ import annotations

import re
import tempfile
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Iterable, Mapping, Optional, Sequence, Tuple

from cdmw.core.paloc_format import (
    LocalizationEntry,
    LocalizationTable,
    PalocFormatError,
    describe_categories,
    encode_paloc,
    parse_paloc,
)

from .ai_translate import token_mismatch
from .language_index import (
    PALOC_DIR,
    PALOC_PREFIX,
    game_path_for,
    language_index,
    language_of,
)


#: The table each group with number keys lives in, for a file that is one table with every group.
OLDER_TABLE_GROUPS = {
    3: "character", 6: "interaction", 7: "item", 8: "itemgroup", 9: "knowledge", 11: "localstringinfo", 12: "lookat",
    13: "multichange", 14: "npc", 15: "patterndescription", 16: "quest", 17: "region", 20: "socket", 22: "sublevel",
    23: "symboltext", 25: "ui", 26: "uisocialaction", 32: "gimmick", 33: "faction", 35: "dyecolorgroup",
    36: "gameadvice", 39: "board", 40: "inventory", 43: "platformservice", 44: "globalgameevent", 45: "entitlement",
    46: "equiptype", 47: "failmessage", 48: "house", 49: "factionoperationgroup", 50: "talktree", 51: "personality",
    52: "bank", 53: "housingobject", 54: "housingroom", 55: "npcname", 56: "managementneedssynergy", 57: "minigame",
    58: "managementbuff", 60: "housingobjectgroup",
}


@dataclass(frozen=True)
class Row:
    """One line, as the table shows it."""

    index: int
    category: int
    key: str
    text: str
    reference: str = ""
    edited: bool = False


@dataclass
class TranslationCatalogue:
    """One language's table, the edits made to it, and an optional reference language."""

    language: str
    table: LocalizationTable
    original: bytes | Mapping[str, bytes]
    #: entry index -> replacement text. Small: a pass touches a handful of 187,521.
    edits: dict = field(default_factory=dict)
    reference_language: str = ""
    reference: Mapping[str, str] = field(default_factory=dict)
    source_ranges: Mapping[str, Tuple[int, int]] = field(default_factory=dict)
    source_containers: Mapping[str, bytes] = field(default_factory=dict)
    row_references: Mapping[int, str] = field(default_factory=dict)
    #: Goes up with every change to `edits`, so a draft is written only when there is something new.
    revision: int = 0
    #: `key\0text`, case-folded, per shipped entry. Folding 291,900 lines on every
    #: keystroke took 0.3 s a search; folding them once makes the scan a plain `in`.
    _folded: Optional[Tuple[str, ...]] = field(default=None, init=False, repr=False, compare=False)
    _groups: Optional[Mapping[int, str]] = field(default=None, init=False, repr=False, compare=False)
    _group_sizes: Mapping[int, int] = field(default_factory=dict, init=False, repr=False, compare=False)

    # ------------------------------------------------------------------ reading

    def __len__(self) -> int:
        return len(self.table.entries)

    def categories(self) -> Mapping[int, str]:
        """Group code to name: the string table that holds the group.

        Most keys are plain numbers, which say nothing about their group; the table's file name
        does (`item`, `quest`, `questdialog`). One older file holds every group in one table, so its
        groups get the names from `OLDER_TABLE_GROUPS`.
        """

        if self._groups is None:
            sizes = Counter(entry.category for entry in self.table.entries)
            names = {code: OLDER_TABLE_GROUPS.get(code, name) if name == "(numeric)" else name
                     for code, name in describe_categories(self.table).items()}
            tables: dict[int, Counter] = {}
            for path, (start, end) in self.source_ranges.items():
                name = path.rsplit("/", 1)[-1].split(".", 1)[0]
                if name.startswith(PALOC_PREFIX):
                    continue
                for entry in self.table.entries[start:end]:
                    tables.setdefault(entry.category, Counter())[name] += 1
            names.update({code: found.most_common(1)[0][0] for code, found in tables.items()})
            self._groups, self._group_sizes = dict(sorted(names.items())), sizes
        return self._groups

    def group_size(self, category: int) -> int:
        self.categories()
        return self._group_sizes.get(category, 0)

    def text_at(self, index: int) -> str:
        if index in self.edits:
            return self.edits[index]
        return self.table.entries[index].text

    def row(self, index: int) -> Row:
        entry = self.table.entries[index]
        return Row(
            index=index,
            category=entry.category,
            key=entry.key,
            text=self.text_at(index),
            reference=self.row_references.get(index, self.reference.get(entry.key, "")),
            edited=index in self.edits,
        )

    # ---------------------------------------------------------------- searching

    def find(
        self,
        needle: str = "",
        *,
        category: Optional[int] = None,
        edited_only: bool = False,
        limit: int = 0,
    ) -> Tuple[int, ...]:
        """Entry indexes matching a plain substring over key and text.

        Case-insensitive, and it searches the *edited* text so a line you just changed
        is still findable by its new wording.
        """

        wanted = needle.strip().casefold()
        folded = self.search_index() if wanted else ()
        out: list[int] = []
        for index, entry in enumerate(self.table.entries):
            if category is not None and entry.category != category:
                continue
            if edited_only and index not in self.edits:
                continue
            if wanted:
                if index in self.edits:
                    haystack = f"{entry.key}\0{self.edits[index]}".casefold()
                else:
                    haystack = folded[index]
                if wanted not in haystack:
                    continue
            out.append(index)
            if limit and len(out) >= limit:
                break
        return tuple(out)

    def search_index(self) -> Tuple[str, ...]:
        """The folded search text, built on first use; the load worker builds it early."""

        if self._folded is None:
            self._folded = tuple(f"{entry.key}\0{entry.text}".casefold() for entry in self.table.entries)
        return self._folded

    def find_regex(self, pattern: str, *, limit: int = 0) -> Tuple[int, ...]:
        """Same, by regular expression. Raises `re.error` for the caller to report."""

        compiled = re.compile(pattern, re.IGNORECASE)
        out: list[int] = []
        for index, entry in enumerate(self.table.entries):
            text = self.edits.get(index, entry.text)
            if compiled.search(entry.key) or compiled.search(text):
                out.append(index)
                if limit and len(out) >= limit:
                    break
        return tuple(out)

    # ----------------------------------------------------------------- editing

    def set_text(self, index: int, text: str) -> bool:
        """Record an edit. Setting a line back to its shipped text clears the edit."""

        if not 0 <= index < len(self.table.entries):
            raise PalocFormatError(f"row {index} is not in this table")
        if text == self.table.entries[index].text:
            self.revert(index)
            return False
        if self.edits.get(index) != text:
            self.edits[index] = text
            self.revision += 1
        return True

    def revert(self, index: int) -> None:
        if self.edits.pop(index, None) is not None:
            self.revision += 1

    def reset(self) -> None:
        if self.edits:
            self.edits.clear()
            self.revision += 1

    def changed_codes(self, index: int) -> Tuple[str, ...]:
        """The game codes (`{Key:Key_Jump}`, `<br/>`, `%1`) an edited line lost or gained."""

        if index not in self.edits:
            return ()
        return token_mismatch(self.table.entries[index].text, self.edits[index])

    def lines_with_changed_codes(self) -> Tuple[int, ...]:
        return tuple(index for index in sorted(self.edits) if self.changed_codes(index))

    @property
    def edit_count(self) -> int:
        return len(self.edits)

    def edited_rows(self) -> Tuple[Row, ...]:
        return tuple(self.row(index) for index in sorted(self.edits))

    # ---------------------------------------------------------------- exporting

    def apply(self) -> LocalizationTable:
        """The table with every pending edit folded in."""

        if not self.edits:
            return self.table
        entries = list(self.table.entries)
        for index, text in self.edits.items():
            entry = entries[index]
            entries[index] = LocalizationEntry(
                category=entry.category, key=entry.key, text=text, reserved=entry.reserved
            )
        return LocalizationTable(entries=tuple(entries), source_container=self.table.source_container)

    def changed_files(self) -> Mapping[str, bytes]:
        """`{game path: bytes}` for the packager, empty when nothing changed."""

        if not self.edits:
            return {}
        if self.source_ranges:
            entries = self.apply().entries
            return {
                path: encode_paloc(
                    LocalizationTable(
                        entries=entries[start:end],
                        source_container=self.source_containers.get(path, b""),
                    )
                )
                for path, (start, end) in self.source_ranges.items()
                if any(start <= index < end for index in self.edits)
            }
        return {game_path_for(self.language): encode_paloc(self.apply())}

    def describe_changes(self, limit: int = 6) -> Tuple[str, ...]:
        lines = []
        for index in sorted(self.edits)[:limit]:
            row = self.row(index)
            was = self.table.entries[row.index].text
            lines.append(f"{row.key}: {was[:40]!r} -> {row.text[:40]!r}")
        return tuple(lines)


# --------------------------------------------------------------------- loading


def load_catalogue(data: bytes | Mapping[str, bytes], language: str) -> TranslationCatalogue:
    if isinstance(data, Mapping):
        entries = []
        ranges = {}
        containers = {}
        for path, payload in sorted(data.items()):
            if language_of(path) != language or ".." in path.replace("\\", "/").split("/"):
                raise PalocFormatError(f"Language table path does not match {language}: {path}")
            table = parse_paloc(payload, name=path)
            start = len(entries)
            entries.extend(table.entries)
            ranges[path] = (start, len(entries))
            containers[path] = table.source_container
        return TranslationCatalogue(
            language=language, table=LocalizationTable(entries=tuple(entries)),
            original=dict(data), source_ranges=ranges, source_containers=containers,
        )
    table = parse_paloc(data, name=game_path_for(language))
    return TranslationCatalogue(
        language=language,
        table=table,
        original=bytes(data),
        source_containers={game_path_for(language): table.source_container},
    )


def attach_reference(
    catalogue: TranslationCatalogue, data: bytes | Mapping[str, bytes], language: str
) -> TranslationCatalogue:
    """Show another language beside the working one.

    A translator needs the source line in view; a proofreader needs the original. Only
    the key-to-text mapping is kept, not a second editable table.
    """

    if isinstance(data, Mapping):
        def section(path: str) -> str:
            name = path.rsplit("/", 1)[-1]
            return "" if name.startswith(PALOC_PREFIX) else name

        reference = {
            (section(path), entry.key): entry.text
            for path, payload in data.items()
            for entry in parse_paloc(payload, name=path).entries
        }
        ranges = catalogue.source_ranges or {game_path_for(catalogue.language): (0, len(catalogue))}
        catalogue.row_references = {
            index: reference.get((section(path), catalogue.table.entries[index].key), "")
            for path, (start, end) in ranges.items()
            for index in range(start, end)
        }
        catalogue.reference = {}
        catalogue.reference_language = language
        return catalogue
    table = parse_paloc(data, name=game_path_for(language))
    catalogue.row_references = {}
    catalogue.reference_language = language
    catalogue.reference = {entry.key: entry.text for entry in table.entries}
    return catalogue


def default_game_root() -> Path:
    from tools.placement_studio import corpus

    return corpus.game_root()


def available_languages(
    game_root: Optional[Path] = None, *, on_progress=None
) -> Tuple[str, ...]:
    """Every language the archives ship, read from the tables without extracting.

    Cached against the package files themselves, because the sweep that answers this
    costs seconds and the answer only changes when the game is patched. See
    `language_index.py` for why the cheap-looking version was the expensive one.
    """

    root = game_root if game_root is not None else default_game_root()
    return language_index(root, on_progress=on_progress).languages


def read_language(language: str, game_root: Optional[Path] = None) -> bytes:
    """Compatibility reader for legacy single-file languages; current callers use read_language_tables."""

    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.core.archive_format import parse_archive_pamt
    from tools.placement_studio import corpus

    root = game_root if game_root is not None else default_game_root()
    wanted = game_path_for(language)

    source = language_index(root).source_for(language)
    if source is not None and source.is_file():
        try:
            entries = parse_archive_pamt(source)
        except Exception:  # noqa: BLE001 - fall through to the full sweep
            entries = []
        for entry in entries:
            if corpus.normalize_game_path(entry.path) == wanted:
                data, _decompressed, _note = read_archive_entry_data(entry)
                return data

    for _package, entry in corpus._iter_archive_entries(root):
        if corpus.normalize_game_path(entry.path) == wanted:
            data, _decompressed, _note = read_archive_entry_data(entry)
            return data
    raise PalocFormatError(f"{wanted} is not in the archives")


def read_language_tables(
    language: str, game_root: Optional[Path] = None, *,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> Mapping[str, bytes]:
    """Read every table of one language while retaining its exact export path."""

    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.core.archive_format import parse_archive_pamt

    root = game_root if game_root is not None else default_game_root()
    sources = language_index(root).tables_for(language)
    if not sources:
        raise PalocFormatError(f"{language} is not in the archives")
    files = {}
    for source in dict.fromkeys(sources.values()):
        if is_cancelled is not None and is_cancelled():
            raise InterruptedError
        entries = parse_archive_pamt(source)
        for entry in entries:
            path = entry.path.replace("\\", "/").strip("/").lower()
            if sources.get(path) != source:
                continue
            if is_cancelled is not None and is_cancelled():
                raise InterruptedError
            files[path] = read_archive_entry_data(entry)[0]
    if files.keys() != sources.keys():
        missing = sorted(sources.keys() - files.keys())
        raise PalocFormatError(f"Language tables changed during loading: {', '.join(missing)}")
    return files


def previous_translation(root: Path, language: str, manager: str) -> tuple | None:
    """Identify a prior translation export before asking to replace it."""
    from cdmw.core.windows_paths import is_junction

    readme = root / "README.txt"
    if not root.is_symlink() and not is_junction(root):
        if not root.exists():
            return None
        if readme.is_file() and not readme.is_symlink():
            with readme.open("rb") as stream:
                marker = stream.readline(256)
            if marker == _translation_marker(language, manager).encode("utf-8"):
                folder, info = root.stat(), readme.stat()
                return (root, folder.st_dev, folder.st_ino, folder.st_mtime_ns,
                        info.st_ino, info.st_mtime_ns)
    raise FileExistsError(f"Choose another mod name or folder to keep the existing output at {root}.")


def _translation_marker(language: str, manager: str) -> str:
    return f"CDMW translation for {language} ({manager})\n"


def export_packages(
    catalogue: TranslationCatalogue,
    *,
    out_root,
    name: str,
    author: str = "",
    version: str = "1.0.0",
    managers: Sequence[str] = ("CDUMM", "DMM"),
    is_cancelled: Optional[Callable[[], bool]] = None,
    approved_previous: tuple | None = None,
):
    """Write one mod package per manager. Returns the results, or () when unchanged."""

    if not name.strip() or re.search(r'[<>:"/\\|?*\x00-\x1f]', name) or name in {".", ".."}:
        raise ValueError("Use a mod name without folder separators or reserved filename characters.")

    def check_cancelled():
        if is_cancelled is not None and is_cancelled():
            raise InterruptedError("Export cancelled")

    check_cancelled()
    files = catalogue.changed_files()
    if not files:
        return ()
    from tools.placement_studio.ops import Plan
    from tools.placement_studio.packaging import PackageMetadata, build_all, package_destinations
    from cdmw.core.atomic_file import atomic_publish_directory, atomic_publish_paths
    from cdmw.core.protected_roots import check_writable

    metadata = PackageMetadata(
        name=name,
        version=version,
        author=author,
        description=(
            f"{catalogue.edit_count} retranslated line(s) for {catalogue.language}."
        ),
    )
    root = Path(out_root)
    check_writable(root)
    destinations = package_destinations(metadata, out_root=root, managers=managers)
    if approved_previous is not None and len(destinations) != 1:
        raise ValueError("Update one translation package at a time.")
    for destination in destinations:
        if approved_previous is None and (destination.exists() or destination.is_symlink()):
            raise FileExistsError(f"Choose another mod name or folder to keep the existing output at {destination}.")
    root.mkdir(parents=True, exist_ok=True)
    # Build all layouts before replacing any previous output. Repeated exports must
    # not retain tables whose edits have since been reverted.
    with tempfile.TemporaryDirectory(prefix=".translation-", dir=root) as staging:
        results = build_all(Plan(name=name), files, metadata, out_root=Path(staging),
                            managers=tuple(managers), write_readme=False)
        for result in results:
            lines = [
                _translation_marker(catalogue.language, result.manager).rstrip(),
                metadata.name, f"Version {metadata.version}", metadata.author, metadata.description,
                "", "Changed language tables", *result.payload_paths, "",
                f"Enable the mod in {result.manager} and select {catalogue.language} in the game.",
                "Check the edited lines, including any formatting and placeholders.", "",
            ]
            (result.root / "README.txt").write_text("\n".join(lines), encoding="utf-8", newline="\n")
        check_cancelled()
        targets = [(result.root, root / result.root.name) for result in results]
        if approved_previous is not None:
            stage, target = targets[0]
            if previous_translation(target, catalogue.language, results[0].manager) != approved_previous:
                raise FileExistsError(f"The translation folder changed. Review it again before replacing {target}.")
            backup = atomic_publish_directory(stage, target, replace_existing=True, retain_backup=True)
            return (replace(results[0], root=target, backup_root=backup),)
        atomic_publish_paths(targets, replace_existing=False, check_cancelled=check_cancelled)
        return tuple(replace(result, root=target) for result, (_stage, target) in zip(results, targets))


#: `language_of`, `game_path_for` and the path constants live in `language_index.py` now
#: -- the module that has to know them to find a table -- and are re-exported here because
#: this is the domain module callers already import.
__all__ = [
    "PALOC_DIR",
    "PALOC_PREFIX",
    "Row",
    "TranslationCatalogue",
    "attach_reference",
    "available_languages",
    "default_game_root",
    "export_packages",
    "game_path_for",
    "language_of",
    "load_catalogue",
    "read_language",
    "read_language_tables",
]
