"""Voice lines and their subtitles: path classification, `<speaker>_<string key>` matching, script sheets.

Named voice lines are `sound/windows/<language>/<speaker>_<string key>.wem`, where the key is a
record of a dialogue string table (`gamedata/stringtable/binary__/<lang>/aidialog.paloc`,
`questdialog`, `sequencer` and their `.dlc_01` tables). The speaker is everything before the
longest suffix that is a key. On the 2026-11-24 corpus this matches 72,601 of the 74,966
English named lines; the rest name keys none of those tables holds.

Localized numeric media (`sound/windows/media/<language>/<id>.wem`) are bank-referenced: they
have a language but no speaker or key.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Container, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from cdmw.domain.archives.resource_paths import VOICE_LANGUAGE_FOLDERS

VOICE_LANGUAGES = VOICE_LANGUAGE_FOLDERS
SUBTITLE_TABLES = ("aidialog", "questdialog", "sequencer")
STRINGTABLE_ROOT = "gamedata/stringtable/binary__"
SUBTITLE_FOLDER_BY_VOICE_LANGUAGE = {
    "chinese(prc)": "zho-cn",
    "english(us)": "eng",
    "french": "fre",
    "german": "ger",
    "japanese": "jpn",
    "korean": "kor",
    "portuguese(br)": "por-br",
    "spanish(es)": "spa-es",
}
SOURCE_ALL = "all"
SOURCE_BASE = "base"
SOURCE_DLC = "dlc_01"
SCRIPT_COLUMNS = ("wem_path", "speaker", "language", "source", "paloc_table", "string_key", "subtitle_text", "wav_file")


@dataclass(frozen=True, slots=True)
class VoiceLine:
    path: str
    language: str
    stem: str
    numeric: bool
    dlc: bool
    speaker: str = ""
    string_key: str = ""

    @property
    def source(self) -> str:
        return SOURCE_DLC if self.dlc else SOURCE_BASE


def classify_wem_path(path: str, *, dlc: bool = False) -> VoiceLine | None:
    """A voice line for a named or localized numeric `.wem`; None for language-free media and others."""

    normalized = str(path or "").replace("\\", "/").strip("/").casefold()
    parts = normalized.split("/")
    if not normalized.endswith(".wem") or parts[:2] != ["sound", "windows"]:
        return None
    stem = parts[-1][:-4]
    if len(parts) == 4 and parts[2] in VOICE_LANGUAGES and not stem.isdigit():
        return VoiceLine(normalized, parts[2], stem, False, dlc)
    if len(parts) == 5 and parts[2] == "media" and parts[3] in VOICE_LANGUAGES and stem.isdigit():
        return VoiceLine(normalized, parts[3], stem, True, dlc)
    return None


def split_speaker_and_key(stem: str, keys: Container[str]) -> tuple[str, str]:
    """(speaker, string key) for a named line: the longest `_`-separated suffix that is a key.

    `keys` holds lower-cased string keys. Returns ("", "") when no suffix is a key; the stem then
    names a key outside the dialogue tables.
    """

    parts = str(stem or "").casefold().split("_")
    for start in range(1, len(parts)):
        candidate = "_".join(parts[start:])
        if candidate in keys:
            return "_".join(parts[:start]), candidate
    return "", ""


def with_speaker(line: VoiceLine, keys: Container[str]) -> VoiceLine:
    if line.numeric:
        return line
    speaker, key = split_speaker_and_key(line.stem, keys)
    if not key:
        return line
    return VoiceLine(line.path, line.language, line.stem, line.numeric, line.dlc, speaker, key)


@dataclass(frozen=True, slots=True)
class Subtitle:
    table: str
    """The string table stem, such as `questdialog` or `questdialog.dlc_01`."""

    text: str


@dataclass(slots=True)
class SubtitleIndex:
    """String key (lower case) -> subtitle, for one subtitle language."""

    language: str
    by_key: dict[str, Subtitle] = field(default_factory=dict)

    def add_table(self, table: str, entries: Iterable[tuple[str, str]]) -> None:
        for key, text in entries:
            self.by_key.setdefault(str(key).casefold(), Subtitle(table, str(text)))

    def __contains__(self, key: object) -> bool:
        return str(key).casefold() in self.by_key

    def get(self, key: str) -> Subtitle | None:
        return self.by_key.get(str(key or "").casefold())

    def __len__(self) -> int:
        return len(self.by_key)


def subtitle_table_paths(subtitle_language: str, tables: Sequence[str] = SUBTITLE_TABLES) -> tuple[str, ...]:
    root = f"{STRINGTABLE_ROOT}/{subtitle_language}"
    paths = []
    for table in tables:
        paths.append(f"{root}/{table}.paloc")
        paths.append(f"{root}/{table}.dlc_01.paloc")
    return tuple(paths)


def table_stem(path: str) -> str:
    name = str(path).replace("\\", "/").rsplit("/", 1)[-1]
    return name[: -len(".paloc")] if name.casefold().endswith(".paloc") else name


@dataclass(frozen=True, slots=True)
class VoiceFilter:
    speaker: str = ""
    language: str = ""
    source: str = SOURCE_ALL
    text: str = ""
    """Matched against the subtitle, the string key and the file name."""

    named_only: bool = False


def filter_voice_lines(lines: Iterable[VoiceLine], wanted: VoiceFilter, subtitles: SubtitleIndex | None = None,
                       *, limit: int = 0, stopped=None) -> list[VoiceLine]:
    """The lines that pass `wanted`. `stopped()` is asked every 20,000 lines; when it says True the
    walk ends early with what it found (the caller is discarding the result)."""

    speaker = wanted.speaker.strip().casefold()
    language = wanted.language.strip().casefold()
    needle = wanted.text.strip().casefold()
    found: list[VoiceLine] = []
    for index, line in enumerate(lines):
        if stopped is not None and index % 20_000 == 0 and stopped():
            break
        if wanted.named_only and line.numeric:
            continue
        if language and line.language != language:
            continue
        if wanted.source == SOURCE_BASE and line.dlc or wanted.source == SOURCE_DLC and not line.dlc:
            continue
        if speaker and line.speaker != speaker:
            continue
        if needle:
            subtitle = subtitles.get(line.string_key) if subtitles is not None and line.string_key else None
            haystack = f"{line.stem} {line.string_key} {subtitle.text if subtitle else ''}".casefold()
            if needle not in haystack:
                continue
        found.append(line)
        if limit and len(found) >= limit:
            break
    return found


def speaker_counts(lines: Iterable[VoiceLine]) -> list[tuple[str, int]]:
    counts: dict[str, int] = {}
    for line in lines:
        if line.speaker:
            counts[line.speaker] = counts.get(line.speaker, 0) + 1
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))


def script_sheet_rows(lines: Iterable[VoiceLine], subtitles: SubtitleIndex | None,
                      wav_files: Mapping[str, str] | None = None) -> list[tuple[str, ...]]:
    rows = []
    for line in lines:
        subtitle = subtitles.get(line.string_key) if subtitles is not None and line.string_key else None
        rows.append((line.path, line.speaker, line.language, line.source, subtitle.table if subtitle else "",
                     line.string_key, subtitle.text if subtitle else "", (wav_files or {}).get(line.path, "")))
    return rows


def format_script_sheet(rows: Iterable[Sequence[str]], *, delimiter: str = ",") -> str:
    """CSV (`,`) or TSV (`\\t`) text with a header row; values with newlines or delimiters are quoted.

    A TSV keeps every record on one line: embedded tabs and newlines become spaces, so a sheet
    opens as one row per line in any editor.
    """

    if delimiter not in (",", "\t"):
        raise ValueError("A script sheet is CSV or TSV.")
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=delimiter, lineterminator="\r\n",
                        quoting=csv.QUOTE_MINIMAL)
    writer.writerow(SCRIPT_COLUMNS)
    for row in rows:
        values = [str(value) for value in row]
        if delimiter == "\t":
            values = [value.replace("\t", " ").replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
                      for value in values]
        writer.writerow(values)
    return buffer.getvalue()


def normalize_dmm_language(value: str) -> str:
    """A DMM `selectedLanguage` as a voice folder name, as far as it can be told; "" when unknown."""

    text = str(value or "").strip().casefold()
    if not text:
        return ""
    if text in VOICE_LANGUAGES:
        return text
    aliases = {"en": "english(us)", "eng": "english(us)", "english": "english(us)", "ko": "korean", "kor": "korean",
               "ja": "japanese", "jpn": "japanese", "zh": "chinese(prc)", "chinese": "chinese(prc)",
               "zho-cn": "chinese(prc)", "fr": "french", "fre": "french", "de": "german", "ger": "german",
               "es": "spanish(es)", "spanish": "spanish(es)", "spa-es": "spanish(es)", "pt": "portuguese(br)",
               "portuguese": "portuguese(br)", "por-br": "portuguese(br)", "pt-br": "portuguese(br)",
               "zh-hans": "chinese(prc)", "es-es": "spanish(es)"}
    return aliases.get(text, "")


def dmm_language_advisory(target_languages: Iterable[str], dmm_selected: str) -> str:
    """What to tell the user when a voice line is written for a language DMM does not mount; "" otherwise."""

    targets = sorted({str(language).casefold() for language in target_languages if language})
    if not targets:
        return ""
    selected = normalize_dmm_language(dmm_selected)
    if not dmm_selected:
        return ("DMM's selected language could not be read. DMM mounts voice files only for the language it is "
                "set to; check it before testing in game.")
    if not selected:
        return (f"DMM is set to {dmm_selected!r}, which is not one of the voice languages; DMM mounts voice files only "
                "for the language it is set to.")
    others = [language for language in targets if language != selected]
    if not others:
        return ""
    return (f"DMM is set to {selected}; voice files for {', '.join(others)} are not mounted until DMM's language "
            "is changed. CDMW does not change DMM's settings.")


__all__ = [
    "SCRIPT_COLUMNS",
    "SOURCE_ALL",
    "SOURCE_BASE",
    "SOURCE_DLC",
    "SUBTITLE_FOLDER_BY_VOICE_LANGUAGE",
    "SUBTITLE_TABLES",
    "VOICE_LANGUAGES",
    "Subtitle",
    "SubtitleIndex",
    "VoiceFilter",
    "VoiceLine",
    "classify_wem_path",
    "dmm_language_advisory",
    "filter_voice_lines",
    "format_script_sheet",
    "normalize_dmm_language",
    "script_sheet_rows",
    "speaker_counts",
    "split_speaker_and_key",
    "subtitle_table_paths",
    "table_stem",
    "with_speaker",
]
