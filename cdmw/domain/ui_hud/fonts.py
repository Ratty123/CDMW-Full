"""Font and cursor replacement rules: which game files can be swapped and what to warn about.

A replacement font must keep the scripts the shipped font covers. The game's interface
fonts are one per language (`basefont_kor.ttf`, `basefont_zho-cn.ttf`...) plus the shared
`basefont.ttf`, so a Latin-only font over `basefont_kor.ttf` would show Korean as
missing glyphs. `coverage_warnings` compares the two fonts' mapped characters per
Unicode block and names each block the replacement drops or thins out badly.

Pure: callers read code points with `cdmw.core.archive_ui_resource_preview`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

__all__ = [
    "CoverageWarning",
    "REPLACEABLE_FONT_ROOT",
    "coverage_warnings",
    "is_replaceable_cursor",
    "is_replaceable_font",
]

REPLACEABLE_FONT_ROOT = "ui/fonts/"
_CURSOR_ROOTS = ("ui/cursor/", "ui/texture/")

# Which interface languages lean on each block, for the warning text.
_BLOCK_LANGUAGES = {
    "Basic Latin": "every language",
    "Latin-1 Supplement": "French, German, Spanish, Italian, Portuguese",
    "Latin Extended": "Polish, Turkish",
    "Cyrillic": "Russian",
    "Arabic": "Arabic",
    "Thai": "Thai",
    "Hangul Syllables": "Korean",
    "Hangul Compatibility Jamo": "Korean",
    "Hiragana": "Japanese",
    "Katakana": "Japanese",
    "CJK Unified Ideographs": "Japanese and Chinese",
    "CJK Symbols and Punctuation": "Japanese and Chinese",
    "Bopomofo": "Traditional Chinese",
    "Halfwidth and Fullwidth Forms": "Japanese, Chinese and Korean",
    "Private Use Area": "the game's icon glyphs",
}

#: A block the shipped font covers with at least this many characters counts as needed.
MIN_NEEDED = 8
#: The replacement must keep at least this share of the shipped characters in a needed block.
MIN_SHARE = 0.9


@dataclass(frozen=True, slots=True)
class CoverageWarning:
    block: str
    shipped: int
    replacement: int
    languages: str

    @property
    def missing(self) -> int:
        return self.shipped - self.replacement

    def text(self) -> str:
        who = f" ({self.languages})" if self.languages else ""
        if not self.replacement:
            return f"{self.block}{who}: the shipped font maps {self.shipped:,} characters, the replacement none."
        return (f"{self.block}{who}: the replacement maps {self.replacement:,} of the shipped font's "
                f"{self.shipped:,} characters.")


def coverage_warnings(
    shipped: Iterable[int],
    replacement: Iterable[int],
    blocks: Sequence[tuple[str, int, int]],
) -> list[CoverageWarning]:
    """Blocks the shipped font needs that the replacement drops or keeps under `MIN_SHARE`."""

    shipped = frozenset(shipped)
    replacement = frozenset(replacement)
    warnings: list[CoverageWarning] = []
    for label, start, end in blocks:
        need = {point for point in shipped if start <= point <= end}
        if len(need) < MIN_NEEDED:
            continue
        kept = len(need & replacement)
        if kept < len(need) * MIN_SHARE:
            warnings.append(CoverageWarning(label, len(need), kept, _BLOCK_LANGUAGES.get(label, "")))
    return warnings


def is_replaceable_font(path: str) -> bool:
    path = str(path or "").replace("\\", "/").lower()
    return path.startswith(REPLACEABLE_FONT_ROOT) and path.endswith((".ttf", ".otf")) and path.count("/") == 2


def is_replaceable_cursor(path: str) -> bool:
    path = str(path or "").replace("\\", "/").lower()
    return path.endswith(".ani") and path.startswith(_CURSOR_ROOTS)
