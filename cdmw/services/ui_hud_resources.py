"""Fonts, cursors and sprite atlases for the UI & HUD Studio (read-only checks).

- `check_font_replacement` parses a candidate font and lists the Unicode blocks the
  shipped font covers that the candidate drops (`cdmw.domain.ui_hud.fonts`).
- `check_cursor_replacement` parses a candidate `.ani` and compares frame sizes.
- `load_atlases` parses every `ui/xml/texture/*.xml` atlas definition; it reads small
  XML files only and never decodes a DDS.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Optional

from cdmw.domain.ui_hud.atlas import AtlasDocument, parse_atlas_xml
from cdmw.domain.ui_hud.fonts import coverage_warnings

__all__ = [
    "FontCheck",
    "check_cursor_replacement",
    "check_font_replacement",
    "load_atlases",
]


@dataclass(frozen=True, slots=True)
class FontCheck:
    family: str
    glyphs: int
    characters: int
    warnings: tuple[str, ...] = ()
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error


def check_font_replacement(shipped: bytes, candidate: bytes) -> FontCheck:
    from cdmw.core.archive_ui_resource_preview import _SCRIPT_BLOCKS, UiResourceError, read_font_info

    try:
        new = read_font_info(candidate)
    except (UiResourceError, ValueError) as exc:
        return FontCheck("", 0, 0, (), f"not a font this game can load: {exc}")
    if not new.code_points:
        return FontCheck(new.names.get("Family", ""), new.glyph_count, 0, (), "the font maps no characters")
    warnings: list[str] = []
    try:
        old = read_font_info(shipped)
    except (UiResourceError, ValueError):
        old = None
    if old is not None:
        warnings = [item.text() for item in coverage_warnings(old.code_points, new.code_points, _SCRIPT_BLOCKS)]
    if new.outline.startswith("CFF"):
        warnings.append("This is a CFF (OpenType) font; the shipped fonts are TrueType, and the game may not load CFF.")
    if new.font_count > 1:
        warnings.append("This is a font collection; only its first font would be used, if any.")
    return FontCheck(new.names.get("Family", ""), new.glyph_count, len(new.code_points), tuple(warnings))


def check_cursor_replacement(shipped: bytes, candidate: bytes) -> tuple[list[str], str]:
    """(warnings, error) for a replacement animated cursor."""

    from cdmw.core.archive_ui_resource_preview import UiResourceError, read_animated_cursor

    try:
        new = read_animated_cursor(candidate)
    except (UiResourceError, ValueError) as exc:
        return [], f"not an animated cursor: {exc}"
    warnings = []
    try:
        old = read_animated_cursor(shipped)
    except (UiResourceError, ValueError):
        old = None
    if old is not None and (old.width, old.height) != (new.width, new.height) and new.width and old.width:
        warnings.append(f"The shipped cursor is {old.width}x{old.height}; this one is {new.width}x{new.height}.")
    return warnings, ""


@dataclass(slots=True)
class AtlasLoad:
    documents: list[AtlasDocument] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)

    @property
    def sprite_count(self) -> int:
        return sum(len(document.sprites) for document in self.documents)


def load_atlases(index, *, stop_event: Optional[threading.Event] = None) -> AtlasLoad:
    load = AtlasLoad()
    for path in index.atlas_paths:
        if stop_event is not None and stop_event.is_set():
            break
        try:
            text = index.read(path).decode("utf-8-sig")
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            load.failed.append(f"{path}: {exc}")
            continue
        load.documents.append(parse_atlas_xml(path, text))
    return load
