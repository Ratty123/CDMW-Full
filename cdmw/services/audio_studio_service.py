"""Read-only work behind Audio & Voiceover: banks, the init-bank mixer, audition and sound configs.

Every function here reads archives or runs a decoder, so call them off the UI thread (the
studio's workers do). Writing goes through the Archive Browser's existing loose-mod export with
`apply_sound_bank_edits`; nothing here changes game archives.
"""

from __future__ import annotations

import hashlib
import os
import re
import struct
import threading
import wave
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from cdmw.core.archive_wwise_pasound import (
    PASOUND_LANGUAGES,
    PasoundBank,
    WwiseNameIndex,
    bank_path_root,
    entry_lookup_from_mapping,
    wwise_name_index_for_archives,
)
from cdmw.domain.audio.bus_mixer import (
    INIT_BANK_PATH,
    BusRow,
    build_bus_rows,
    init_bank_refusal,
)
from cdmw.domain.audio.hirc_tree import BankTree, MediaReference, build_bank_tree
from cdmw.domain.cancellation import raise_if_cancelled

SOUND_CONFIG_PATHS = ("sound/soundconfig.xml", "sound/charactersoundconfig.xml")
AUDIO_ARCHIVE_PREFIXES = ("sound/", "soundcommon/", "gamedata/stringtable/binary__/")
LOCALIZED_BANK_FOLDERS = ("english(us)", "korean", "chinese(prc)")
"""The language folders the game ships localized banks in (2026-11-24)."""

WAVEFORM_BUCKETS = 480
_MAXIMUM_WAV_FRAMES_FOR_ENVELOPE = 48_000 * 60 * 20


class AudioStudioError(ValueError):
    pass


def scan_audio_archive_entries(
    game_root: Path | str,
    *,
    stop_event: threading.Event | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    resident_source=None,
) -> tuple[dict[str, tuple[object, ...]], tuple[object, ...]]:
    """Scan PAMT tables under ``game_root`` for audio, soundbank, and dialogue string entries."""
    from cdmw.core.archive_format import discover_pamt_files, parse_archive_pamt

    root = Path(str(game_root or "").strip())
    if not str(root) or not root.is_dir():
        raise AudioStudioError("Set your Crimson Desert game folder in Browse Archives or Settings first.")
    if resident_source is not None:
        catalogue = resident_source.open(stop_event, package_root=root)
        grouped: dict[str, list[object]] = {}
        flat: list[object] = []
        for entry in catalogue.matching(
            (".pasound", ".bnk", ".wem", ".xml", ".paloc"),
            active_only=False,
            stop_event=stop_event,
        ):
            norm = _virtual_path(entry)
            if norm.startswith(AUDIO_ARCHIVE_PREFIXES):
                grouped.setdefault(norm, []).append(entry)
                flat.append(entry)
        catalogue.validate_sources(stop_event)
        return {key: tuple(value) for key, value in grouped.items()}, tuple(flat)
    tables = list(discover_pamt_files(root))
    grouped: dict[str, list[object]] = {}
    flat: list[object] = []
    for index, table in enumerate(tables, 1):
        raise_if_cancelled(stop_event, "Scanning audio archives was cancelled.")
        try:
            parsed = parse_archive_pamt(table)
        except Exception:  # noqa: BLE001 - one unreadable package must not hide the rest
            parsed = ()
        for entry in parsed:
            norm = _virtual_path(entry)
            if norm.startswith(AUDIO_ARCHIVE_PREFIXES):
                grouped.setdefault(norm, []).append(entry)
                flat.append(entry)
        if on_progress is not None:
            on_progress(index, len(tables))
    mapping = {key: tuple(value) for key, value in grouped.items()}
    return mapping, tuple(flat)


_LISTING_LOCK = threading.Lock()
_LISTING: dict[str, object] = {}


def _package_stamp(root: Path) -> tuple:
    from cdmw.core.archive_format import discover_pamt_files

    stamps = []
    for table in discover_pamt_files(root):
        try:
            state = Path(table).stat()
        except OSError:
            continue
        stamps.append((str(table), state.st_mtime_ns, state.st_size))
    return tuple(stamps)


@dataclass(frozen=True, slots=True)
class AudioArchiveFiles:
    """The game's sound files for a worker.

    Browse Archives' file list is held by its archive reader, not by the window, so the window's own
    lists are empty. `capture` runs on the UI thread; everything else belongs on a worker.
    """

    source: object | None
    game_root: str
    listed: tuple = ()
    """A flat listing the window does hold (a small test window, or an older one)."""

    @classmethod
    def capture(cls, browser) -> AudioArchiveFiles:
        from cdmw.core.archive_resident_index import ResidentArchiveSource

        edit = getattr(browser, "archive_package_root_edit", None)
        root = str(edit.text() or "").strip() if edit is not None and hasattr(edit, "text") else ""
        service = getattr(browser, "archive_catalogue_service", None)
        source = ResidentArchiveSource.capture(service, root) if root and service is not None else None
        return cls(source, root, tuple(getattr(browser, "archive_entries", None) or ()))

    def listing(self, stop_event: threading.Event | None = None) -> tuple[Mapping, tuple]:
        """`(entries by path, entries)` of every sound, bank and dialogue file, kept until the archives change."""

        if self.listed:
            grouped: dict[str, list[object]] = {}
            for entry in self.listed:
                grouped.setdefault(_virtual_path(entry), []).append(entry)
            return {key: tuple(value) for key, value in grouped.items()}, self.listed
        root = Path(self.game_root)
        if self.source is not None:
            self.source.open(stop_event, package_root=root)  # refuses archives that changed since they were loaded
            key = (self.game_root, self.source)
        else:
            key = (self.game_root, _package_stamp(root) if self.game_root and root.is_dir() else ())
        with _LISTING_LOCK:
            if _LISTING.get("key") == key:
                return _LISTING["mapping"], _LISTING["entries"]
        mapping, entries = scan_audio_archive_entries(self.game_root, stop_event=stop_event, resident_source=self.source)
        with _LISTING_LOCK:
            _LISTING.clear()
            _LISTING.update(key=key, mapping=mapping, entries=entries)
        return mapping, entries

    def banks(self, stop_event: threading.Event | None = None) -> tuple:
        """Every sound bank the game loads."""

        return self._matching((".bnk",), stop_event)

    def banks_and_media(self, stop_event: threading.Event | None = None) -> tuple:
        """Every sound bank and every loose `.wem` the game loads."""

        return self._matching((".bnk", ".wem"), stop_event)

    def banks_and_copies_of(self, source_id: int, stop_event: threading.Event | None = None) -> tuple:
        """Every sound bank, and the loose copies of one sound: what a replacement of that sound may change."""

        name = f"{int(source_id)}.wem"
        if self.source is not None and not self.listed:
            copies = self.source.open(stop_event).by_basename.get(name, ())
        else:
            copies = (item for item in self.listing(stop_event)[1] if _virtual_path(item).rsplit("/", 1)[-1] == name)
        return (*self.banks(stop_event), *copies)

    def by_path(self, stop_event: threading.Event | None = None) -> Mapping:
        if self.source is not None and not self.listed:
            return self.source.open(stop_event).by_path
        return self.listing(stop_event)[0]

    def _matching(self, extensions: tuple[str, ...], stop_event) -> tuple:
        if self.source is not None and not self.listed:
            return tuple(self.source.open(stop_event).matching(extensions, stop_event=stop_event))
        return tuple(item for item in self.listing(stop_event)[1]
                     if str(getattr(item, "extension", "") or "").lower() in extensions)


def _virtual_path(entry) -> str:
    return str(getattr(entry, "path", "") or "").replace("\\", "/").strip("/").casefold()


EntriesLookup = Callable[[str], Sequence[object]]


def lookup_from_browser_mapping(entries_by_normalized_path: Mapping[str, Sequence[object]]) -> EntriesLookup:
    """A path lookup over Browse Archives' `archive_entries_by_normalized_path`, keys `path.casefold()`."""

    mapping = entries_by_normalized_path or {}

    def lookup(path: str) -> Sequence[object]:
        found = mapping.get(str(path).replace("\\", "/").strip("/").casefold())
        if not found:
            return ()
        return tuple(found) if isinstance(found, (list, tuple)) else (found,)

    return lookup


def active_entry(lookup: EntriesLookup, path: str):
    from cdmw.domain.archives.filters import active_archive_entry_for_virtual_path

    entries = tuple(lookup(path))
    if not entries:
        return None
    return entries[0] if len(entries) == 1 else active_archive_entry_for_virtual_path(entries)


def name_index_for(entries_by_normalized_path: Mapping[str, Sequence[object]], *, language: str = "english(us)"):
    """The shared Wwise name index (built on first use), or None when the archives hold no `.pasound`."""

    return wwise_name_index_for_archives(entry_lookup_from_mapping(entries_by_normalized_path), language=language)


# --------------------------------------------------------------------------- banks


@dataclass(frozen=True, slots=True)
class BankChoice:
    root: str
    bank: PasoundBank
    path: str
    """Archive path of the numeric bank file for this bank."""

    @property
    def label(self) -> str:
        where = "" if self.root == "sound" else f" ({self.root})"
        return f"{self.bank.name}{where}"


def bank_choices(names: WwiseNameIndex, lookup: EntriesLookup, *, language: str = "english(us)") -> tuple[BankChoice, ...]:
    """Every named bank whose file the archives hold, sorted by name."""

    folders = [language] + [item for item in LOCALIZED_BANK_FOLDERS if item != language]
    choices: list[BankChoice] = []
    for root, bank in names.banks():
        candidates = ([f"{root}/windows/{folder}/{bank.file_name}" for folder in folders] if bank.localized
                      else [f"{root}/windows/{bank.file_name}"])
        path = next((candidate for candidate in candidates if lookup(candidate)), "")
        if path:
            choices.append(BankChoice(root, bank, path))
    return tuple(sorted(choices, key=lambda item: (item.bank.name.casefold(), item.root)))


@dataclass(frozen=True, slots=True)
class BankView:
    path: str
    root: str
    bank_name: str
    tree: BankTree
    embedded_media: tuple[tuple[int, int, int], ...]
    """(source id, preview subsong, size) for every sound the bank embeds."""

    object_count: int
    decoded_count: int
    version: int
    notes: tuple[str, ...] = ()


def load_bank_view(lookup: EntriesLookup, path: str, names: WwiseNameIndex | None, *,
                   stop_event: threading.Event | None = None) -> BankView:
    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.core.archive_wwise_bank import read_embedded_media
    from cdmw.core.archive_wwise_hirc import PARSED, read_hirc_graph

    entry = active_entry(lookup, path)
    if entry is None:
        raise AudioStudioError(f"The archives hold no {path}.")
    raise_if_cancelled(stop_event, "Reading the bank was cancelled.")
    data = read_archive_entry_data(entry)[0]
    raise_if_cancelled(stop_event, "Reading the bank was cancelled.")
    graph = read_hirc_graph(data)
    root, short_id, _language = bank_path_root(path)
    embedded = read_embedded_media(data)
    tree = build_bank_tree(graph, names=names, root=root, embedded_media=(item.source_id for item in embedded))
    notes = []
    if graph.version and not graph.nodes:
        notes.append(f"Bank version {graph.version} is not decoded.")
    if tree.truncated:
        notes.append("The bank is large; the tree shows its first objects only.")
    return BankView(
        path, root, names.bank_name(short_id, root=root) if names is not None else "", tree,
        tuple((item.source_id, item.ordinal, item.size) for item in embedded),
        len(graph.nodes), sum(1 for node in graph.nodes if node.status == PARSED), graph.version, tuple(notes),
    )


# --------------------------------------------------------------------------- init-bank mixer


@dataclass(frozen=True, slots=True)
class MixerView:
    path: str
    rows: tuple[BusRow, ...]
    notes: tuple[str, ...] = ()


def load_mixer_view(lookup: EntriesLookup, names: WwiseNameIndex | None, *, path: str = INIT_BANK_PATH,
                    stop_event: threading.Event | None = None) -> MixerView:
    """The runtime init bank's buses. Refuses any other bank, the `soundcommon/` copy included."""

    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.core.archive_wwise_bank_plan import build_sound_bank_editor_model
    from cdmw.core.archive_wwise_hirc import read_hirc_graph

    refusal = init_bank_refusal(path)
    if refusal:
        raise AudioStudioError(refusal)
    entry = active_entry(lookup, path)
    if entry is None:
        raise AudioStudioError(f"The archives hold no {path}; scan the game's archives first.")
    data = read_archive_entry_data(entry)[0]
    raise_if_cancelled(stop_event, "Reading the init bank was cancelled.")
    graph = read_hirc_graph(data)
    rows = build_bus_rows(graph, build_sound_bank_editor_model(data), names=names)
    notes = []
    if any(row.name_source == "hash_matched" for row in rows):
        notes.append("Names marked as guessed were found by hashing likely words; the game does not store "
                     "normal bus names.")
    return MixerView(path, rows, tuple(notes))


# --------------------------------------------------------------------------- audition


@dataclass(frozen=True, slots=True)
class AuditionRequest:
    bank_path: str = ""
    """The bank whose embedded media to play (with `subsong`), or "" for a loose `.wem`."""

    subsong: int = 0
    wem_path: str = ""
    source_id: int = 0
    """For a bank Sound that plays loose media: the `.wem` is looked up by this id."""


@dataclass(frozen=True, slots=True)
class AuditionResult:
    wav_path: str
    source_path: str
    envelope: tuple[float, ...]
    duration_seconds: float
    loop: tuple[float, float] | None = None
    markers: tuple[tuple[float, str], ...] = ()
    detail: str = ""


def loose_media_paths(source_id: int, *, languages: Iterable[str] = PASOUND_LANGUAGES) -> tuple[str, ...]:
    """Where the game keeps a numeric `<id>.wem`: language-free first, then each language folder."""

    name = f"{int(source_id)}.wem"
    paths = [f"sound/windows/media/{name}", f"soundcommon/windows/media/{name}"]
    paths += [f"sound/windows/media/{language}/{name}" for language in languages]
    return tuple(paths)


def audition_request_for_media(bank_path: str, media: MediaReference,
                               embedded: Sequence[tuple[int, int, int]], lookup: EntriesLookup) -> AuditionRequest:
    # A localized bank can reuse a numeric media ID across languages. Try that
    # language first, then neutral recordings, before the general fallback list.
    root, _bank_id, language = bank_path_root(bank_path)
    roots = ("soundcommon", "sound") if root == "soundcommon" else ("sound", "soundcommon")
    preferred = [f"{base}/windows/media/{language}/{media.source_id}.wem" for base in roots] if language else []
    preferred.extend(f"{base}/windows/media/{media.source_id}.wem" for base in roots)
    candidates = dict.fromkeys((*preferred, *loose_media_paths(media.source_id)))
    loose = next((path for path in candidates if lookup(path)), "")
    # A prefetched or streamed sound embeds only the start of its media; the loose file is the whole sound.
    if loose and (not media.embedded or media.stream != "in memory"):
        return AuditionRequest(wem_path=loose, source_id=media.source_id)
    if media.embedded:
        subsong = next((ordinal for source_id, ordinal, _size in embedded if source_id == media.source_id), 0)
        if subsong:
            return AuditionRequest(bank_path=bank_path, subsong=subsong, source_id=media.source_id)
    if loose:
        return AuditionRequest(wem_path=loose, source_id=media.source_id)
    raise AudioStudioError(f"Media {media.source_id} is neither in this bank nor a loose .wem in the archives.")


def _cache_name(entry, subsong: int, data: bytes) -> str:
    digest = hashlib.sha256(f"{entry.path}|{subsong}|".encode("utf-8"))
    digest.update(data)
    return digest.hexdigest()[:32] + ".wav"


def wav_envelope(path: Path, buckets: int = WAVEFORM_BUCKETS) -> tuple[tuple[float, ...], float]:
    """Peak amplitude per bucket (0..1) of a 16-bit PCM WAV, and its duration in seconds."""

    with wave.open(str(path), "rb") as handle:
        channels, width, rate, frames = (handle.getnchannels(), handle.getsampwidth(), handle.getframerate(),
                                         handle.getnframes())
        if width != 2 or channels < 1 or rate <= 0:
            return (), (frames / rate if rate else 0.0)
        frames_to_read = min(frames, _MAXIMUM_WAV_FRAMES_FOR_ENVELOPE)
        raw = handle.readframes(frames_to_read)
    count = len(raw) // 2
    if count == 0:
        return (), frames / rate
    samples = struct.unpack(f"<{count}h", raw[: count * 2])
    step = max(1, count // max(1, buckets))
    peaks = []
    for start in range(0, count, step):
        window = samples[start:start + step]
        peaks.append(max(abs(min(window)), abs(max(window))) / 32768.0)
    return tuple(peaks[:buckets]), frames / rate


def decode_audition(lookup: EntriesLookup, request: AuditionRequest, cache_dir: Path, *,
                    stop_event: threading.Event | None = None) -> AuditionResult:
    """Decodes one sound to a cached WAV with its waveform, loop points and markers.

    The WAV is written to a temporary name and renamed into the cache, so a cancelled or failed
    decode never leaves a partial file under the final name.
    """

    from cdmw.core.archive_audio import export_archive_audio_as_wav
    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.core.archive_wwise_bank import (
        read_bank_embedded_bytes,
        read_embedded_media,
    )
    from cdmw.core.archive_wwise_stream import read_wem_stream_info, wem_stream_summary
    from cdmw.core.temp_cache import (
        AUDIO_AUDITION_CACHE_DIRNAME,
        app_temp_cache_build,
        app_temp_cache_use,
        request_app_temp_cache_prune,
    )

    path = request.bank_path or request.wem_path
    entry = active_entry(lookup, path)
    if entry is None:
        raise AudioStudioError(f"The archives hold no {path}.")
    raise_if_cancelled(stop_event, "Audition cancelled.")
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    # The stream metadata and cached WAV must refer to the same archive revision.
    data = read_archive_entry_data(entry)[0]
    target = cache_dir / _cache_name(entry, request.subsong, data)
    raise_if_cancelled(stop_event, "Audition cancelled.")
    if not target.is_file():
        with app_temp_cache_build(target):
            if not target.is_file():
                partial = target.with_suffix(f".{threading.get_ident()}.part.wav")
                try:
                    export_archive_audio_as_wav(entry, partial, subsong=request.subsong if request.bank_path else 0)
                    raise_if_cancelled(stop_event, "Audition cancelled.")
                    partial.replace(target)
                finally:
                    partial.unlink(missing_ok=True)
    else:
        try:
            os.utime(target, None)
        except OSError:
            pass
    raise_if_cancelled(stop_event, "Audition cancelled.")
    with app_temp_cache_use(target):
        if request.bank_path:
            media = next((item for item in read_embedded_media(data) if item.ordinal == request.subsong), None)
            data = read_bank_embedded_bytes(data, media) if media is not None else b""
        info = read_wem_stream_info(data)
        envelope, duration = wav_envelope(target)
    if cache_dir.name == AUDIO_AUDITION_CACHE_DIRNAME:
        request_app_temp_cache_prune(root=cache_dir.parent)
    loop = markers = None
    detail = ""
    if info is not None:
        rate = float(info.sample_rate or 1)
        detail = wem_stream_summary(info)
        if info.loop is not None:
            loop = (info.loop[0] / rate, info.loop[1] / rate)
        markers = tuple((marker.position / rate, marker.label) for marker in info.markers)
    return AuditionResult(str(target), path, envelope, duration, loop, markers or (), detail)


def clear_audition_cache(cache_dir: Path) -> int:
    """Deletes cached audition WAVs; returns how many went."""

    removed = 0
    folder = Path(cache_dir)
    if not folder.is_dir():
        return 0
    for item in folder.glob("*.wav"):
        try:
            item.unlink()
            removed += 1
        except OSError:
            continue
    return removed


# --------------------------------------------------------------------------- DMM language


def dmm_selected_language(install: Path | str | None) -> str:
    """DMM's `selectedLanguage` from its `config.json`, read only; "" when unknown.

    DMM serves files under a language folder only for the language selected in DMM, so a voice
    line written for another language is not mounted (in game 2026-11-02).
    """

    import json

    if not install:
        return ""
    try:
        value = json.loads((Path(install) / "config.json").read_text(encoding="utf-8")).get("selectedLanguage")
    except (OSError, ValueError, AttributeError):
        return ""
    return str(value).strip() if isinstance(value, str) else ""


# --------------------------------------------------------------------------- sound configs


@dataclass(frozen=True, slots=True)
class SoundConfigView:
    path: str
    text: str
    named: tuple[tuple[str, str], ...] = field(default_factory=tuple)
    """(word, what `.pasound` says it is) for words in the file that name a Wwise object."""


_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_]{2,}")


def read_sound_configs(lookup: EntriesLookup, names: WwiseNameIndex | None) -> tuple[SoundConfigView, ...]:
    """The two read-only sound config XMLs, with the words in them that `.pasound` names."""

    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.core.archive_wwise_pasound import wwise_short_id

    views = []
    for path in SOUND_CONFIG_PATHS:
        entry = active_entry(lookup, path)
        if entry is None:
            continue
        text = read_archive_entry_data(entry)[0].decode("utf-8-sig", errors="replace")
        named: dict[str, str] = {}
        if names is not None:
            for word in dict.fromkeys(match.group(0) for match in _WORD.finditer(text)):
                described = names.describe_id(wwise_short_id(word), root="sound")
                if described:
                    named[word] = described
        views.append(SoundConfigView(path, text, tuple(sorted(named.items()))))
    return tuple(views)


__all__ = [
    "AudioArchiveFiles",
    "LOCALIZED_BANK_FOLDERS",
    "SOUND_CONFIG_PATHS",
    "AudioStudioError",
    "AuditionRequest",
    "AuditionResult",
    "BankChoice",
    "BankView",
    "MixerView",
    "SoundConfigView",
    "active_entry",
    "audition_request_for_media",
    "bank_choices",
    "clear_audition_cache",
    "decode_audition",
    "dmm_selected_language",
    "load_bank_view",
    "load_mixer_view",
    "lookup_from_browser_mapping",
    "loose_media_paths",
    "name_index_for",
    "read_sound_configs",
    "wav_envelope",
]
