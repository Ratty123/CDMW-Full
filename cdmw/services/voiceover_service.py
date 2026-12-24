"""Voiceover & Script and batch audio work: catalog, subtitles, WAV + script export, replacements, WwiseConsole.

Everything here reads archives, runs ffmpeg/vgmstream/WwiseConsole or writes files, so it runs on
the studio's workers. Output is staged and published whole: an export folder appears complete
or not at all, and WwiseConsole's work folder is removed whatever happens. Game archives are
only read; replacements are returned as bytes for the loose-mod export.
"""

from __future__ import annotations

import hashlib

import os
import shutil
import struct
import tempfile
import threading
import uuid
import wave
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from cdmw.domain.audio.audio_batch_plan import (
    ROUTE_PCM,
    ROUTE_WEM_AS_IS,
    ROUTE_WWISE_VORBIS,
    TARGET_MEDIA,
    TARGET_NAMED_VOICE,
    VOICE_CHANNELS,
    VOICE_SAMPLE_RATE,
    BatchPlan,
    BatchPlanError,
    ConversionSource,
    NormalizationSpec,
    ReplacementInput,
    detect_wwise_console,
    loudnorm_filter,
    peak_normalize_pcm16,
    split_bank_sound,
    vorbis_header_refusal,
    wsources_xml,
    wwise_console_commands,
)
from cdmw.domain.audio.voiceover_matching import (
    SubtitleIndex,
    VoiceLine,
    classify_wem_path,
    format_script_sheet,
    script_sheet_rows,
    subtitle_table_paths,
    table_stem,
    with_speaker,
)
from cdmw.domain.cancellation import RunCancelled, raise_if_cancelled
from cdmw.services.audio_studio_service import (
    AudioStudioError,
    EntriesLookup,
    active_entry,
)

WWISE_TIMEOUT_SECONDS = 900.0
_LOCALIZED_BANK_FOLDERS = ("english(us)", "korean", "chinese(prc)")


# --------------------------------------------------------------------------- catalog


def _is_dlc(entry) -> bool:
    try:
        return str(entry.package_folder).replace("\\", "/").casefold().startswith("dlc/")
    except (AttributeError, TypeError, ValueError):
        return "/dlc/" in str(getattr(entry, "pamt_path", "")).replace("\\", "/").casefold()


def scan_voice_lines(entries: Iterable[object], *, stop_event: threading.Event | None = None) -> tuple[VoiceLine, ...]:
    """Every named and localized numeric voice `.wem` in the listing, one per path (the copy the game loads)."""

    from cdmw.domain.archives.filters import active_archive_entry_for_virtual_path

    grouped: dict[str, list[object]] = {}
    for index, entry in enumerate(entries):
        if index % 100_000 == 0:
            raise_if_cancelled(stop_event, "Listing voice lines was cancelled.")
        path = str(getattr(entry, "path", "") or "")
        if path[-4:].casefold() != ".wem":
            continue
        grouped.setdefault(path.replace("\\", "/").strip("/").casefold(), []).append(entry)
    lines = []
    for path, group in grouped.items():
        active = group[0] if len(group) == 1 else active_archive_entry_for_virtual_path(group)
        line = classify_wem_path(path, dlc=_is_dlc(active))
        if line is not None:
            lines.append(line)
    lines.sort(key=lambda item: (item.numeric, item.language, item.stem))
    return tuple(lines)


def load_subtitles(lookup: EntriesLookup, subtitle_language: str, *,
                   stop_event: threading.Event | None = None) -> SubtitleIndex:
    """The dialogue string tables of one subtitle language (base first, then `.dlc_01`)."""

    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.core.paloc_format import parse_paloc

    index = SubtitleIndex(subtitle_language)
    for path in subtitle_table_paths(subtitle_language):
        raise_if_cancelled(stop_event, "Reading subtitles was cancelled.")
        entry = active_entry(lookup, path)
        if entry is None:
            continue
        table = parse_paloc(read_archive_entry_data(entry)[0], name=path)
        index.add_table(table_stem(path), ((item.key, item.text) for item in table.entries))
    return index


def attach_speakers(lines: Sequence[VoiceLine], subtitles: SubtitleIndex) -> tuple[VoiceLine, ...]:
    keys = subtitles.by_key
    return tuple(with_speaker(line, keys) for line in lines)


@dataclass(frozen=True, slots=True)
class VoiceCatalog:
    lines: tuple[VoiceLine, ...]
    subtitles: SubtitleIndex
    matched: int

    @property
    def named(self) -> int:
        return sum(1 for line in self.lines if not line.numeric)


def build_voice_catalog(entries: Iterable[object], lookup: EntriesLookup, subtitle_language: str = "eng", *,
                        stop_event: threading.Event | None = None) -> VoiceCatalog:
    lines = scan_voice_lines(entries, stop_event=stop_event)
    subtitles = load_subtitles(lookup, subtitle_language, stop_event=stop_event)
    lines = attach_speakers(lines, subtitles)
    return VoiceCatalog(lines, subtitles, sum(1 for line in lines if line.string_key))


# --------------------------------------------------------------------------- export


@dataclass(frozen=True, slots=True)
class ExportResult:
    folder: str
    wav_count: int
    sheet_path: str
    failures: tuple[tuple[str, str], ...] = ()


def _unique_folder(parent: Path, name: str) -> Path:
    candidate = parent / name
    number = 2
    while candidate.exists():
        candidate = parent / f"{name} ({number})"
        number += 1
    return candidate


def export_voice_lines(lines: Sequence[VoiceLine], lookup: EntriesLookup, out_dir: Path, *, subtitles: SubtitleIndex | None,
                       delimiter: str = ",", name: str = "voice_export", stop_event: threading.Event | None = None,
                       on_progress: Callable[[int, int], None] | None = None,
                       export_wav: Callable | None = None) -> ExportResult:
    """WAVs (one folder per language) plus a script sheet, published as one finished folder.

    A cancelled or failed export removes its staging folder and leaves nothing behind.
    """

    if export_wav is None:
        from cdmw.core.archive_audio import export_archive_audio_as_wav as export_wav
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    staging = out_dir / f".cdmw-export-{uuid.uuid4().hex[:10]}"
    staging.mkdir()
    wav_files: dict[str, str] = {}
    failures: list[tuple[str, str]] = []
    try:
        for index, line in enumerate(lines):
            raise_if_cancelled(stop_event, "Export cancelled.")
            entry = active_entry(lookup, line.path)
            relative = f"{line.language}/{line.stem}.wav"
            if entry is None:
                failures.append((line.path, "not in the archives"))
                continue
            target = staging / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                export_wav(entry, target)
                wav_files[line.path] = relative
            except (OSError, ValueError) as error:
                failures.append((line.path, str(error)))
            if on_progress is not None:
                on_progress(index + 1, len(lines))
        raise_if_cancelled(stop_event, "Export cancelled.")
        extension = "tsv" if delimiter == "\t" else "csv"
        sheet = staging / f"script.{extension}"
        rows = script_sheet_rows(lines, subtitles, wav_files)
        sheet.write_text(format_script_sheet(rows, delimiter=delimiter), encoding="utf-8-sig", newline="")
        final = _unique_folder(out_dir, name)
        staging.replace(final)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return ExportResult(str(final), len(wav_files), str(final / sheet.name), tuple(failures))


# --------------------------------------------------------------------------- inputs and normalization


def read_wav_frames(path: Path) -> tuple[int, int, int, bytes]:
    """(channels, sample width, rate, frames) of a WAV."""

    with wave.open(str(path), "rb") as handle:
        return handle.getnchannels(), handle.getsampwidth(), handle.getframerate(), handle.readframes(handle.getnframes())


def write_wav(path: Path, channels: int, rate: int, frames: bytes) -> None:
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(frames)


def ffmpeg_path() -> str:
    from cdmw.core.archive_audio import _ffmpeg_candidates

    found = next(iter(_ffmpeg_candidates()), None)
    return str(found) if found is not None else ""


def prepare_input_wav(source: Path, output: Path, *, sample_rate: int, channels: int, spec: NormalizationSpec,
                      stop_event: threading.Event | None = None, ffmpeg: str | None = None) -> tuple[Path, str]:
    """A 16-bit WAV at the rate and channels asked for, normalized as `spec` says; returns (path, note).

    Uses ffmpeg when it is present (any input, `loudnorm` when asked). Without ffmpeg only a WAV
    that already has the right format is accepted, and `loudnorm` falls back to peak normalization.
    """

    from cdmw.core.common import run_process_with_cancellation

    spec = spec.validated()
    source, output = Path(source), Path(output)
    ffmpeg = ffmpeg_path() if ffmpeg is None else ffmpeg
    note = ""
    use_loudnorm = spec.mode == "loudnorm" and bool(ffmpeg)
    if ffmpeg:
        command = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(source)]
        if use_loudnorm:
            command += ["-af", loudnorm_filter(spec)]
        command += ["-ar", str(sample_rate), "-ac", str(channels), "-sample_fmt", "s16", "-f", "wav", str(output)]
        code, _stdout, stderr = run_process_with_cancellation(command, stop_event, timeout_seconds=300)
        if code != 0 or not output.is_file():
            raise AudioStudioError(f"ffmpeg could not read {source.name}: {(stderr or '').strip()[-300:]}")
    else:
        if source.suffix.casefold() != ".wav":
            raise AudioStudioError(f"{source.name} needs ffmpeg to be converted; only WAV is read without it.")
        have_channels, width, rate, frames = read_wav_frames(source)
        if (have_channels, width, rate) != (channels, 2, sample_rate):
            raise AudioStudioError(f"{source.name} is {have_channels} channel(s), {8 * width}-bit, {rate} Hz; without "
                                   f"ffmpeg it must already be {channels} channel(s), 16-bit, {sample_rate} Hz.")
        write_wav(output, channels, rate, frames)
    if spec.mode == "peak" or (spec.mode == "loudnorm" and not use_loudnorm):
        have_channels, _width, rate, frames = read_wav_frames(output)
        scaled, gain = peak_normalize_pcm16(frames, target_db=spec.peak_db)
        write_wav(output, have_channels, rate, scaled)
        note = f"peak normalized ({gain:+.1f} dB)" + (" instead of loudnorm (no ffmpeg)" if spec.mode == "loudnorm" else "")
    elif use_loudnorm:
        note = "loudness normalized (ffmpeg loudnorm)"
    return output, note


def input_duration(path: Path, *, ffmpeg: str | None = None, stop_event: threading.Event | None = None) -> float | None:
    """Seconds of audio in a user file: read directly for WAV, through ffmpeg otherwise; None if unknown."""

    path = Path(path)
    if path.suffix.casefold() == ".wav":
        try:
            with wave.open(str(path), "rb") as handle:
                return handle.getnframes() / float(handle.getframerate() or 1)
        except (OSError, wave.Error, EOFError):
            return None
    if path.suffix.casefold() == ".wem":
        from cdmw.core.archive_wwise_stream import read_wem_stream_info

        info = read_wem_stream_info(path.read_bytes())
        return info.duration_seconds if info is not None else None
    with tempfile.TemporaryDirectory(prefix="cdmw_measure_") as folder:
        try:
            measured, _note = prepare_input_wav(path, Path(folder) / "m.wav", sample_rate=48_000, channels=1,
                                                spec=NormalizationSpec(), ffmpeg=ffmpeg, stop_event=stop_event)
        except AudioStudioError:
            return None
        return input_duration(measured)


# --------------------------------------------------------------------------- WwiseConsole


def wwise_console_candidates(environ: Mapping[str, str] | None = None, *, glob=None) -> tuple[str, ...]:
    """Where a Wwise install keeps WwiseConsole.exe: WWISEROOT, then the Audiokinetic folders."""

    import glob as glob_module

    environ = os.environ if environ is None else environ
    glob = glob or glob_module.glob
    relative = os.path.join("Authoring", "x64", "Release", "bin", "WwiseConsole.exe")
    found = []
    if environ.get("WWISEROOT"):
        found.append(os.path.join(environ["WWISEROOT"], relative))
    for variable in ("ProgramFiles(x86)", "ProgramFiles"):
        base = environ.get(variable)
        if base:
            found.extend(sorted(glob(os.path.join(base, "Audiokinetic", "Wwise*", relative)), reverse=True))
    return tuple(dict.fromkeys(found))


def find_wwise_console(configured: str = "") -> tuple[str, str]:
    """(WwiseConsole.exe path, note); the configured path wins when it exists. Reads no archives."""

    candidates = ([configured] if configured else []) + list(wwise_console_candidates())
    return detect_wwise_console(candidates, is_file=os.path.isfile)


def windows_short_path(path: str) -> str:
    """The 8.3 short form of an existing Windows path, or "" when there is none."""

    if os.name != "nt":
        return ""
    try:
        import ctypes

        buffer = ctypes.create_unicode_buffer(1024)
        size = ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, len(buffer))
        return buffer.value if 0 < size < len(buffer) else ""
    except (AttributeError, OSError, ValueError):
        return ""


@dataclass(slots=True)
class WwiseConsoleEncoder:
    """Encodes WAVs to Wwise Vorbis with the user's WwiseConsole, in a throwaway work folder."""

    console: str
    work_root: Path
    conversion: str = "Vorbis Quality High"
    run: Callable | None = None
    short_path: Callable[[str], str] = windows_short_path
    last_log: list[str] = field(default_factory=list)

    def encode(self, inputs: Sequence[tuple[Path, str]], *, stop_event: threading.Event | None = None) -> dict[str, bytes]:
        """{output name: .wem bytes} for (prepared WAV, output name) pairs; the work folder is always removed."""

        from cdmw.core.common import run_process_with_cancellation

        run = self.run or run_process_with_cancellation
        if not self.console or not Path(self.console).is_file():
            raise BatchPlanError("WwiseConsole.exe was not found. " + detect_wwise_console((), is_file=os.path.isfile)[1])
        self.work_root = Path(self.work_root)
        self.work_root.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix="cdmw_wwise_", dir=str(self.work_root)))
        try:
            sources_dir = work / "sources"
            output_dir = work / "out"
            sources_dir.mkdir()
            output_dir.mkdir()
            sources = []
            for index, (wav, output_name) in enumerate(inputs, start=1):
                input_name = f"src_{index:05d}.wav"
                shutil.copyfile(wav, sources_dir / input_name)
                sources.append(ConversionSource(input_name, f"out_{index:05d}.wem"))
            listing = work / "cdmw.wsources"
            root_argument = self._path(sources_dir)
            listing.write_text(wsources_xml(root_argument, sources, conversion=self.conversion), encoding="utf-8")
            project = work / "project" / "cdmw_conversion.wproj"
            create, convert = wwise_console_commands(self.console, str(project), str(listing), str(output_dir),
                                                     short_path=self.short_path)
            for command in (create, convert):
                raise_if_cancelled(stop_event, "WwiseConsole conversion cancelled.")
                code, stdout, stderr = run(command, stop_event, timeout_seconds=WWISE_TIMEOUT_SECONDS)
                self.last_log = (stdout or "").splitlines()[-40:] + (stderr or "").splitlines()[-40:]
                if code != 0:
                    tail = " ".join(((stderr or "") + " " + (stdout or "")).split())[-400:]
                    raise BatchPlanError(f"WwiseConsole {command[1]} failed (exit {code}): {tail}")
            produced = {path.name: path for path in output_dir.rglob("*.wem")}
            result = {}
            for (_wav, output_name), source in zip(inputs, sources):
                found = produced.get(source.output_name)
                if found is None:
                    raise BatchPlanError(f"WwiseConsole did not write {output_name}.")
                result[output_name] = found.read_bytes()
            return result
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def _path(self, path: Path) -> str:
        from cdmw.domain.audio.audio_batch_plan import tool_path_argument

        return tool_path_argument(str(path), short_path=self.short_path)


# --------------------------------------------------------------------------- batch replace


def _media_id(target: str) -> int | None:
    """The numeric media id a target names, or None for a named voice line."""

    bank_sound = split_bank_sound(target)
    if bank_sound is not None:
        return bank_sound[1]
    stem = str(target).rsplit("/", 1)[-1][:-4]
    return int(stem) if stem.isdigit() else None


def _original_media(target: str, lookup: EntriesLookup) -> bytes:
    """The shipped sound a target replaces: its `.wem`, or the copy a bank holds."""

    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.core.archive_wwise_bank import read_bank_embedded_bytes, read_embedded_media

    bank_sound = split_bank_sound(target)
    path, source_id = bank_sound if bank_sound is not None else (target, 0)
    entry = active_entry(lookup, path)
    if entry is None:
        raise AudioStudioError(f"The archives hold no {path}.")
    data = read_archive_entry_data(entry)[0]
    if bank_sound is None:
        return data
    embedded = next((item for item in read_embedded_media(data) if item.source_id == source_id), None)
    if embedded is None:
        raise AudioStudioError(f"{path} does not embed media {source_id}.")
    return read_bank_embedded_bytes(data, embedded)


def target_kind(path: str) -> str:
    line = classify_wem_path(path)
    if line is not None and not line.numeric:
        return TARGET_NAMED_VOICE
    return TARGET_MEDIA


def measure_batch(pairs: Sequence[tuple[str, str]], lookup: EntriesLookup, *, stop_event: threading.Event | None = None,
                  ffmpeg: str | None = None) -> tuple[ReplacementInput, ...]:
    """(target archive path, user file) pairs with the durations and sizes the guardrails compare."""

    from cdmw.core.archive_wwise_stream import read_wem_stream_info

    measured = []
    for target, source in pairs:
        raise_if_cancelled(stop_event, "Measuring the batch was cancelled.")
        original = _original_media(target, lookup)
        info = read_wem_stream_info(original)
        new_duration = input_duration(Path(source), ffmpeg=ffmpeg, stop_event=stop_event)
        rate = info.sample_rate if info is not None else VOICE_SAMPLE_RATE
        channels = info.channels if info is not None else VOICE_CHANNELS
        pcm = int(new_duration * rate * channels * 2) if new_duration else 0
        line = classify_wem_path(target)
        measured.append(ReplacementInput(target, str(source), target_kind(target),
                                         info.duration_seconds if info is not None else None, new_duration,
                                         len(original), pcm, line.language if line is not None else ""))
    return tuple(measured)


def _media_language(path: str) -> str:
    """The language folder of localized media, or "" for language-free media."""

    bank_sound = split_bank_sound(path)
    if bank_sound is not None:
        return _bank_language(bank_sound[0])
    parts = str(path).replace("\\", "/").strip("/").casefold().split("/")
    return parts[3] if len(parts) == 5 and parts[2] == "media" else ""


def _bank_language(path: str) -> str:
    """The language folder of a localized bank (`sound/windows/<language>/<id>.bnk`), or ""."""

    parts = str(path).replace("\\", "/").strip("/").casefold().split("/")
    return parts[2] if len(parts) == 4 else ""


def _banks_holding_media(plan: BatchPlan, archive_entries: Sequence[object], cache: dict[str, bytes], *,
                         stop_event: threading.Event | None, on_log: Callable[[str], None]) -> dict[int, list]:
    """{media id: banks whose bytes hold that id}, reading every bank once and keeping only those.

    Localized media (`sound/windows/media/<language>/<id>.wem`) are matched only against language-free
    banks and the banks of the same language folder: a bank of another language is never retargeted
    to media that language does not get.
    """

    from cdmw.core.archive_audio import active_archive_entries
    from cdmw.core.archive_extraction import read_archive_entry_data

    languages = {media_id: _media_language(item.target_path) for item in plan.items
                 if target_kind(item.target_path) == TARGET_MEDIA
                 and (media_id := _media_id(item.target_path)) is not None}
    ids = set(languages)
    if not ids:
        return {}
    banks = active_archive_entries([entry for entry in archive_entries
                                    if str(getattr(entry, "path", "")).casefold().endswith(".bnk")])
    on_log(f"Looking for the banks that play {len(ids):,} media id(s) among {len(banks):,} banks...")
    needles = {media_id: struct.pack("<I", media_id) for media_id in ids}
    found: dict[int, list] = {}
    for index, bank in enumerate(banks):
        if index % 100 == 0:
            raise_if_cancelled(stop_event, "Batch replace cancelled.")
        folder = _bank_language(str(getattr(bank, "path", "")))
        wanted = [media_id for media_id in needles if not languages.get(media_id) or folder in ("", languages[media_id])]
        if not wanted:
            continue
        data = read_archive_entry_data(bank)[0]
        hits = [media_id for media_id in wanted if needles[media_id] in data]
        if hits:
            cache[str(bank.path).replace("\\", "/").casefold()] = data
            for media_id in hits:
                found.setdefault(media_id, []).append(bank)
    return found


@dataclass(frozen=True, slots=True)
class BatchOutput:
    files: tuple[tuple[str, bytes], ...]
    notes: tuple[str, ...]


def build_batch_replacements(plan: BatchPlan, lookup: EntriesLookup, archive_entries: Sequence[object], *,
                             work_root: Path, encoder: WwiseConsoleEncoder | None = None,
                             stop_event: threading.Event | None = None,
                             on_log: Callable[[str], None] | None = None,
                             media_out: dict | None = None) -> BatchOutput:
    """Every file the plan writes, as (archive path, bytes). Any refusal stops the whole batch.

    Banks that play several replaced media get every change: each media edit reads the bank as the
    previous edit left it. `media_out`, when given, receives {target: (finished replacement .wem,
    SHA-256 of the shipped target, banks rewritten for it)}: what an `audio_edit` component keeps.
    """

    from cdmw.core.archive_audio import (
        _named_wem_replacement,
        build_wwise_media_replacement,
        build_wwise_replacement_media,
    )
    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.core.archive_wwise_stream import read_wem_stream_info

    log = on_log or (lambda _message: None)
    if plan.refused:
        raise BatchPlanError(f"{len(plan.refused)} item(s) are refused; remove them first. {plan.refused[0].refusal}")
    if plan.needs_wwise and encoder is None:
        raise BatchPlanError("This batch needs WwiseConsole, which is not configured.")
    work_root = Path(work_root)
    work_root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="cdmw_batch_", dir=str(work_root)))
    notes: list[str] = []
    try:
        originals: dict[str, bytes] = {}
        infos = {}
        for item in plan.items:
            originals[item.target_path] = _original_media(item.target_path, lookup)
            infos[item.target_path] = read_wem_stream_info(originals[item.target_path])

        # 1. Prepare every user file (normalized WAV, or the .wem itself).
        prepared: dict[str, Path] = {}
        for index, item in enumerate(plan.items):
            raise_if_cancelled(stop_event, "Batch replace cancelled.")
            if item.route == ROUTE_WEM_AS_IS:
                prepared[item.target_path] = Path(item.source_path)
                continue
            info = infos[item.target_path]
            rate = info.sample_rate if info is not None else VOICE_SAMPLE_RATE
            channels = info.channels if info is not None else VOICE_CHANNELS
            path, note = prepare_input_wav(Path(item.source_path), work / f"in_{index:05d}.wav", sample_rate=rate,
                                           channels=channels, spec=plan.normalization, stop_event=stop_event)
            prepared[item.target_path] = path
            if note:
                log(f"{item.target_path}: {note}")

        # 2. Encode the Vorbis items in one WwiseConsole run and check what it wrote.
        encoded: dict[str, Path] = {}
        vorbis = [item for item in plan.items if item.route == ROUTE_WWISE_VORBIS]
        if vorbis:
            log(f"Encoding {len(vorbis):,} file(s) with WwiseConsole...")
            names = {item.target_path: f"item_{index:05d}.wem" for index, item in enumerate(vorbis)}
            outputs = encoder.encode([(prepared[item.target_path], names[item.target_path]) for item in vorbis],
                                     stop_event=stop_event)
            for item in vorbis:
                data = outputs[names[item.target_path]]
                info = infos[item.target_path]
                expected = (info.channels, info.sample_rate) if info is not None else (VOICE_CHANNELS, VOICE_SAMPLE_RATE)
                refusal = vorbis_header_refusal(read_wem_stream_info(data), channels=expected[0], sample_rate=expected[1])
                if refusal:
                    raise BatchPlanError(f"{item.target_path}: {refusal}")
                path = work / names[item.target_path]
                path.write_bytes(data)
                encoded[item.target_path] = path

        # 3. Build the files: named lines alone, bank media with every bank that plays them.
        files: dict[str, bytes] = {}
        bank_cache: dict[str, bytes] = {}
        banks_by_media = _banks_holding_media(plan, archive_entries, bank_cache, stop_event=stop_event, on_log=log)

        def read_bank(bank) -> bytes:
            key = str(bank.path).replace("\\", "/").casefold()
            if key not in bank_cache:
                bank_cache[key] = read_archive_entry_data(bank)[0]
            return bank_cache[key]

        for item in plan.items:
            raise_if_cancelled(stop_event, "Batch replace cancelled.")
            original = originals[item.target_path]
            source = encoded.get(item.target_path) or prepared[item.target_path]
            if target_kind(item.target_path) == TARGET_NAMED_VOICE:
                files[item.target_path] = _named_wem_replacement(original, Path(source))
                if media_out is not None:
                    media_out[item.target_path] = (Path(source).read_bytes(), hashlib.sha256(original).hexdigest(), ())
                continue
            media = build_wwise_replacement_media(original, Path(source))
            source_id = _media_id(item.target_path)
            playing = banks_by_media.get(source_id, [])
            language = _media_language(item.target_path)
            if language and language not in _LOCALIZED_BANK_FOLDERS:
                notes.append(f"No {language} bank folder ships; which bank plays {language} media is not measured, so only "
                             "language-free banks were updated.")
            # A sound stored only inside banks has no loose file to write.
            loose = [] if split_bank_sound(item.target_path) else [active_entry(lookup, item.target_path)]
            replacement = build_wwise_media_replacement(
                source_id, media, original_media=original, wem_entries=loose, bank_entries=playing,
                read_entry=read_bank, stop_event=stop_event, on_log=log,
            )
            for entry, data in replacement.payloads:
                key = str(entry.path).replace("\\", "/").strip("/").casefold()
                files[key] = data
                if key.endswith(".bnk"):
                    bank_cache[str(entry.path).replace("\\", "/").casefold()] = data
            notes.extend(replacement.notes)
            if media_out is not None:
                media_out[item.target_path] = (bytes(media), hashlib.sha256(original).hexdigest(), tuple(sorted(
                    {str(entry.path).replace("\\", "/").strip("/").casefold()
                     for entry, _data in replacement.payloads
                     if str(entry.path).casefold().endswith(".bnk")})))
            if item.route == ROUTE_PCM:
                log(f"{item.target_path}: PCM")
        return BatchOutput(tuple(sorted(files.items())), tuple(dict.fromkeys(notes)))
    finally:
        shutil.rmtree(work, ignore_errors=True)


__all__ = [
    "BatchOutput",
    "ExportResult",
    "RunCancelled",
    "VoiceCatalog",
    "WwiseConsoleEncoder",
    "attach_speakers",
    "build_batch_replacements",
    "build_voice_catalog",
    "export_voice_lines",
    "find_wwise_console",
    "input_duration",
    "load_subtitles",
    "measure_batch",
    "prepare_input_wav",
    "scan_voice_lines",
    "target_kind",
    "windows_short_path",
    "wwise_console_candidates",
]
