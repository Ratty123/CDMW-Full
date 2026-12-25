"""Changed lines, kept between sessions.

A translation pass is hours of typing, or money spent at an AI provider, and the changes live
in memory until a mod is built. This module writes them to one small file per language (or per
opened `.paloc` file) while they are made, and puts them back when that table is loaded again.

A draft names a line by its table and key, never by its position: a game update adds lines and
moves the ones after them. It also keeps the text the line had, so a restored change can say
that the game has changed the line since.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional

from cdmw.core.atomic_file import atomic_write_text

FORMAT = "cdmw-translation-draft"
SUFFIX = ".json"


@dataclass(frozen=True)
class Restored:
    """What came back when a table was loaded."""

    lines: int = 0
    #: Lines whose text in the game is no longer the one the change was made to.
    changed_since: int = 0
    #: Lines that are no longer in the table.
    missing: int = 0
    error: str = ""


def draft_file(folder: Path, language: str, source: str = "") -> Path:
    if not source:
        return Path(folder) / f"{language}{SUFFIX}"
    digest = hashlib.sha256(str(Path(source).resolve()).casefold().encode("utf-8")).hexdigest()[:16]
    return Path(folder) / f"{language}-file-{digest}{SUFFIX}"


def _paths(catalogue) -> Iterator[tuple[str, int, int]]:
    if catalogue.source_ranges:
        for path, (start, end) in catalogue.source_ranges.items():
            yield path, start, end
    else:
        yield "", 0, len(catalogue)


def save_draft(folder: Path, catalogue, edits, source: str = "") -> None:
    """Write `edits` (entry index to text), or remove the draft when there are none."""

    target = draft_file(folder, catalogue.language, source)
    if not edits:
        target.unlink(missing_ok=True)
        return
    entries, tables = catalogue.table.entries, {}
    ordered = sorted(edits)
    for path, start, end in _paths(catalogue):
        lines = [[entries[index].key, entries[index].text, edits[index]] for index in ordered if start <= index < end]
        if lines:
            tables[path] = lines
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(target, json.dumps(
        {"format": FORMAT, "version": 1, "language": catalogue.language, "source": source,
         "lines": len(edits), "tables": tables}, ensure_ascii=False))


def restore_draft(folder: Path, catalogue, source: str = "") -> Restored:
    """Put a draft's changes back into a table that was just loaded."""

    target = draft_file(folder, catalogue.language, source)
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        if data["format"] != FORMAT:
            raise ValueError("it is not a translation draft")
        tables = {str(path): [(str(key), str(was), str(text)) for key, was, text in lines]
                  for path, lines in data["tables"].items()}
    except FileNotFoundError:
        return Restored()
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        kept = target.with_suffix(".damaged")
        try:
            target.replace(kept)  # the next change writes a new draft; this one stays for the user
        except OSError:
            kept = target
        return Restored(error=f"{kept}: {error}")
    restored = changed = missing = 0
    entries = catalogue.table.entries
    for path, start, end in _paths(catalogue):
        lines = tables.pop(path, ())
        if not lines:
            continue
        index_of = {entries[index].key: index for index in range(start, end)}
        for key, was, text in lines:
            index = index_of.get(key)
            if index is None:
                missing += 1
                continue
            changed += entries[index].text != was
            restored += bool(catalogue.set_text(index, text))
    missing += sum(len(lines) for lines in tables.values())
    return Restored(restored, changed, missing)


def latest_draft(folder: Path) -> Optional[tuple[str, int]]:
    """`(language, changed lines)` of the newest draft of a game language, for the start page."""

    try:
        files = sorted((path for path in Path(folder).glob(f"*{SUFFIX}") if "-file-" not in path.name),
                       key=lambda path: path.stat().st_mtime, reverse=True)
    except OSError:
        return None
    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data["format"] == FORMAT:
                return str(data["language"]), int(data["lines"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return None


__all__ = ["Restored", "draft_file", "latest_draft", "restore_draft", "save_draft"]
