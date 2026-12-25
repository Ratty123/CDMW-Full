"""Batch audio replacement: which route each item takes, the guardrails it trips, normalization, WwiseConsole.

Routes:

- `wem_as_is`: the user's `.wem` is used unchanged (checked against the original's codec);
- `pcm`: bank-referenced media (numeric `.wem`) become 16-bit PCM shaped like the original; the
  banks that play them are switched to PCM (in game 2026-11-02);
- `wwise_vorbis`: the user's own Wwise 2023.1 `WwiseConsole.exe` encodes Wwise Vorbis. Named voice
  lines need it for anything but a `.wem`: the game asks Wwise to decode them as Vorbis, so PCM
  would not play. Without WwiseConsole such an item is refused, never written another way.

Nothing here runs a process or touches files; `cdmw.services.voiceover_service` does.
"""

from __future__ import annotations

import math
import struct
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import PureWindowsPath
from xml.sax.saxutils import quoteattr

ROUTE_WEM_AS_IS = "wem_as_is"
ROUTE_PCM = "pcm"
ROUTE_WWISE_VORBIS = "wwise_vorbis"
ROUTE_REFUSED = "refused"

TARGET_NAMED_VOICE = "named_voice"
TARGET_MEDIA = "media"
"""A numeric `.wem` a bank plays (sound effects, music, localized media)."""

AUDIO_INPUTS = (".wav", ".ogg", ".mp3", ".flac")
PCM_SIZE_WARNING_RATIO = 4.0
DURATION_WARNING_SECONDS = 0.5
DURATION_WARNING_RATIO = 0.10
DURATION_LARGE_RATIO = 0.50
PEAK_TARGET_RANGE_DB = (-30.0, 0.0)
MAXIMUM_PEAK_GAIN_DB = 30.0
LOUDNESS_TARGET_RANGE_LUFS = (-40.0, -5.0)
VOICE_SAMPLE_RATE = 48_000
VOICE_CHANNELS = 1
VORBIS_FORMAT_TAG = 0xFFFF
DEFAULT_CONVERSION = "Vorbis Quality High"

WWISE_SETUP_HELP = (
    "Named voice lines play as Wwise Vorbis, which only Audiokinetic's own encoder writes. Install the free "
    "Wwise 2023.1 authoring tools (the version these banks were built with) through the Audiokinetic Launcher, "
    "then choose its WwiseConsole.exe (Authoring\\x64\\Release\\bin) in Audio & Voiceover > Replacements > Options. "
    "Or replace the line with a .wem you encoded yourself."
)


class BatchPlanError(ValueError):
    pass


def bank_sound_target(bank_path: str, source_id: int) -> str:
    """The target name of a sound stored only inside a bank: `<bank path>#<media id>`."""

    return f"{str(bank_path).replace(chr(92), '/').strip('/').casefold()}#{int(source_id)}"


def split_bank_sound(target: str) -> tuple[str, int] | None:
    """(bank path, media id) of a `bank_sound_target`, or None for a `.wem` path."""

    bank, mark, source_id = str(target).rpartition("#")
    if not mark or not bank.casefold().endswith(".bnk") or not source_id.isdigit():
        return None
    return bank, int(source_id)


@dataclass(frozen=True, slots=True)
class NormalizationSpec:
    mode: str = "none"
    """`none`, `peak` (pure-Python 16-bit WAV) or `loudnorm` (ffmpeg, falling back to peak)."""

    peak_db: float = -1.0
    loudness_lufs: float = -16.0
    true_peak_db: float = -1.5
    loudness_range: float = 11.0

    def validated(self) -> NormalizationSpec:
        if self.mode not in ("none", "peak", "loudnorm"):
            raise BatchPlanError(f"Unknown normalization {self.mode!r}.")
        low, high = PEAK_TARGET_RANGE_DB
        if not low <= self.peak_db <= high:
            raise BatchPlanError(f"The peak target must be between {low:g} and {high:g} dBFS.")
        low, high = LOUDNESS_TARGET_RANGE_LUFS
        if not low <= self.loudness_lufs <= high:
            raise BatchPlanError(f"The loudness target must be between {low:g} and {high:g} LUFS.")
        if not -9.0 <= self.true_peak_db <= 0.0 or not 1.0 <= self.loudness_range <= 20.0:
            raise BatchPlanError("The true peak must be -9..0 dBTP and the loudness range 1..20 LU.")
        return self


def loudnorm_filter(spec: NormalizationSpec) -> str:
    """The ffmpeg `-af` value for the spec (single pass)."""

    spec = spec.validated()
    return f"loudnorm=I={spec.loudness_lufs:g}:TP={spec.true_peak_db:g}:LRA={spec.loudness_range:g}"


def peak_normalize_pcm16(frames: bytes, *, target_db: float = -1.0) -> tuple[bytes, float]:
    """Scales 16-bit little-endian PCM so its peak sits at `target_db` dBFS; returns (frames, gain dB).

    Gain is limited to +30 dB so near-silence is not blown up into noise; silence is returned as is.
    Samples are clipped to the 16-bit range after rounding.
    """

    low, high = PEAK_TARGET_RANGE_DB
    if not low <= target_db <= high:
        raise BatchPlanError(f"The peak target must be between {low:g} and {high:g} dBFS.")
    count = len(frames) // 2
    if count == 0:
        return bytes(frames), 0.0
    samples = struct.unpack(f"<{count}h", bytes(frames[: count * 2]))
    peak = max(max(samples), -min(samples))
    if peak == 0:
        return bytes(frames), 0.0
    target = 32767.0 * (10.0 ** (target_db / 20.0))
    gain = min(target / peak, 10.0 ** (MAXIMUM_PEAK_GAIN_DB / 20.0))
    scaled = [max(-32768, min(32767, round(sample * gain))) for sample in samples]
    out = struct.pack(f"<{count}h", *scaled) + bytes(frames[count * 2:])
    return out, 20.0 * math.log10(gain)


@dataclass(frozen=True, slots=True)
class ReplacementInput:
    target_path: str
    source_path: str
    target_kind: str
    original_duration: float | None = None
    new_duration: float | None = None
    original_size: int = 0
    new_pcm_size: int = 0
    """Estimated size if the new audio became PCM (rate x channels x 2 x seconds)."""

    language: str = ""


@dataclass(frozen=True, slots=True)
class BatchItem:
    target_path: str
    source_path: str
    route: str
    warnings: tuple[str, ...] = ()
    refusal: str = ""

    @property
    def refused(self) -> bool:
        return self.route == ROUTE_REFUSED


@dataclass(frozen=True, slots=True)
class BatchPlan:
    items: tuple[BatchItem, ...]
    normalization: NormalizationSpec = field(default_factory=NormalizationSpec)
    advisories: tuple[str, ...] = ()

    @property
    def writable(self) -> tuple[BatchItem, ...]:
        return tuple(item for item in self.items if not item.refused)

    @property
    def refused(self) -> tuple[BatchItem, ...]:
        return tuple(item for item in self.items if item.refused)

    @property
    def needs_wwise(self) -> bool:
        return any(item.route == ROUTE_WWISE_VORBIS for item in self.items)


def choose_route(target_kind: str, source_path: str, *, wwise_available: bool, prefer_vorbis: bool = False) -> tuple[str, str]:
    """(route, refusal reason) for one item."""

    suffix = PureWindowsPath(str(source_path)).suffix.casefold()
    if suffix == ".wem":
        return ROUTE_WEM_AS_IS, ""
    if suffix not in AUDIO_INPUTS:
        return ROUTE_REFUSED, f"{suffix or 'This file'} is not audio CDMW reads; use WAV, OGG, MP3, FLAC or a .wem."
    if target_kind == TARGET_NAMED_VOICE:
        if wwise_available:
            return ROUTE_WWISE_VORBIS, ""
        return ROUTE_REFUSED, WWISE_SETUP_HELP
    if target_kind != TARGET_MEDIA:
        return ROUTE_REFUSED, f"Unknown target kind {target_kind!r}."
    if prefer_vorbis and wwise_available:
        return ROUTE_WWISE_VORBIS, ""
    return ROUTE_PCM, ""


def duration_warning(original: float | None, new: float | None) -> str:
    if not original or new is None or original <= 0:
        return ""
    delta = new - original
    ratio = abs(delta) / original
    if abs(delta) < DURATION_WARNING_SECONDS and ratio < DURATION_WARNING_RATIO:
        return ""
    size = "much " if ratio >= DURATION_LARGE_RATIO else ""
    if delta < 0:
        return (f"{size}shorter than the original ({new:.2f} s against {original:.2f} s): lines timed to the "
                "original (subtitles, lip sync, music cues) end early.")
    return (f"{size}longer than the original ({new:.2f} s against {original:.2f} s): where the game keeps the "
            "original's timing (music tracks, cutscenes) it is cut off.")


def size_warning(route: str, original_size: int, new_pcm_size: int) -> str:
    if route != ROUTE_PCM or original_size <= 0 or new_pcm_size <= 0:
        return ""
    ratio = new_pcm_size / original_size
    if ratio < PCM_SIZE_WARNING_RATIO:
        return ""
    return (f"as PCM it is about {ratio:,.1f} times the original's size ({new_pcm_size:,} bytes against "
            f"{original_size:,}); sounds held in memory cost that much more.")


def plan_batch(inputs: Sequence[ReplacementInput], *, wwise_available: bool, normalization: NormalizationSpec | None = None,
               prefer_vorbis: bool = False, advisories: Iterable[str] = ()) -> BatchPlan:
    """Every item with its route and warnings. Duplicate targets are refused rather than guessed at."""

    spec = (normalization or NormalizationSpec()).validated()
    seen: set[str] = set()
    items = []
    for item in inputs:
        target = str(item.target_path).replace("\\", "/").strip("/").casefold()
        if target in seen:
            items.append(BatchItem(target, item.source_path, ROUTE_REFUSED, refusal="This file is already in the batch."))
            continue
        seen.add(target)
        route, refusal = choose_route(item.target_kind, item.source_path, wwise_available=wwise_available,
                                      prefer_vorbis=prefer_vorbis)
        warnings = tuple(text for text in (
            duration_warning(item.original_duration, item.new_duration),
            size_warning(route, item.original_size, item.new_pcm_size),
            "normalization does not apply to a .wem used as is." if route == ROUTE_WEM_AS_IS and spec.mode != "none" else "",
        ) if text)
        items.append(BatchItem(target, item.source_path, route, warnings, refusal))
    return BatchPlan(tuple(items), spec, tuple(text for text in advisories if text))


# --------------------------------------------------------------------------- WwiseConsole


@dataclass(frozen=True, slots=True)
class ConversionSource:
    input_name: str
    """File name inside the work folder's `sources` directory (ASCII; CDMW copies inputs there)."""

    output_name: str


def wsources_xml(root: str, sources: Sequence[ConversionSource], *, conversion: str = DEFAULT_CONVERSION) -> str:
    """The `.wsources` list WwiseConsole's `convert-external-source` reads."""

    if not sources:
        raise BatchPlanError("Nothing to convert.")
    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             f"<ExternalSourcesList SchemaVersion=\"1\" Root={quoteattr(str(root))}>"]
    for source in sources:
        for name in (source.input_name, source.output_name):
            if not name.isascii() or "/" in name or "\\" in name or name.startswith("."):
                raise BatchPlanError(f"{name!r} is not a plain file name.")
        lines.append(f"  <Source Path={quoteattr(source.input_name)} Conversion={quoteattr(conversion)} "
                     f"Destination={quoteattr(source.output_name)}/>")
    lines.append("</ExternalSourcesList>")
    return "\n".join(lines) + "\n"


def tool_path_argument(path: str, *, short_path=None) -> str:
    """A path as a Windows command-line argument a console tool reads correctly.

    The `\\\\?\\` long-path prefix is removed (tools treat it as part of the name). A path with
    non-ASCII characters or one longer than 240 characters is replaced by its 8.3 short form when
    `short_path(path)` gives one; otherwise it is refused, so a tool is never handed a path it
    would mangle.
    """

    text = str(path)
    if text.startswith("\\\\?\\UNC\\"):
        text = "\\\\" + text[8:]
    elif text.startswith("\\\\?\\"):
        text = text[4:]
    if text.isascii() and len(text) <= 240:
        return text
    shorter = short_path(text) if callable(short_path) else ""
    if shorter and shorter.isascii() and len(shorter) <= 240:
        return shorter
    raise BatchPlanError(
        f"WwiseConsole cannot be given {text!r}: it has non-ASCII characters or is too long, and Windows offers "
        "no short name for it. Choose a work folder with a short, plain path."
    )


def wwise_console_commands(console: str, project: str, wsources: str, output: str, *, short_path=None) -> tuple[list[str], list[str]]:
    """(create project, convert) argument lists for WwiseConsole 2023.1."""

    console_arg = tool_path_argument(console, short_path=short_path)
    project_arg = tool_path_argument(project, short_path=short_path)
    create = [console_arg, "create-new-project", project_arg, "--platform", "Windows", "--quiet"]
    convert = [console_arg, "convert-external-source", project_arg, "--platform", "Windows",
               "--source-file", tool_path_argument(wsources, short_path=short_path),
               "--output", tool_path_argument(output, short_path=short_path), "--quiet"]
    return create, convert


def vorbis_header_refusal(info, *, channels: int, sample_rate: int) -> str:
    """Why WwiseConsole's output is not the Wwise Vorbis `.wem` asked for; "" when it is.

    `info` is a `WemStreamInfo` (or None when the file is not RIFF).
    """

    if info is None:
        return "WwiseConsole's output is not a RIFF .wem."
    if info.codec_tag != VORBIS_FORMAT_TAG:
        return f"WwiseConsole wrote {info.codec} (format 0x{info.codec_tag:04X}), not Wwise Vorbis; check the conversion settings."
    if info.channels != channels or info.sample_rate != sample_rate:
        return (f"WwiseConsole wrote {info.channels} channel(s) at {info.sample_rate} Hz; the original is "
                f"{channels} channel(s) at {sample_rate} Hz.")
    return ""


def detect_wwise_console(candidates: Iterable[str], *, is_file) -> tuple[str, str]:
    """(path, note): the first WwiseConsole.exe that exists, preferring a Wwise 2023.1 install."""

    found = [str(path) for path in candidates if path and is_file(str(path))]
    preferred = [path for path in found if "2023.1" in path]
    if preferred:
        return preferred[0], ""
    if found:
        return found[0], ("This WwiseConsole is not from a folder named for Wwise 2023.1, the version the game's banks "
                          "use; its Vorbis may not play. Prefer a 2023.1 install.")
    return "", WWISE_SETUP_HELP


__all__ = [
    "AUDIO_INPUTS",
    "DEFAULT_CONVERSION",
    "PCM_SIZE_WARNING_RATIO",
    "ROUTE_PCM",
    "ROUTE_REFUSED",
    "ROUTE_WEM_AS_IS",
    "ROUTE_WWISE_VORBIS",
    "TARGET_MEDIA",
    "TARGET_NAMED_VOICE",
    "VOICE_CHANNELS",
    "VOICE_SAMPLE_RATE",
    "VORBIS_FORMAT_TAG",
    "WWISE_SETUP_HELP",
    "BatchItem",
    "BatchPlan",
    "BatchPlanError",
    "ConversionSource",
    "NormalizationSpec",
    "ReplacementInput",
    "bank_sound_target",
    "choose_route",
    "detect_wwise_console",
    "duration_warning",
    "loudnorm_filter",
    "peak_normalize_pcm16",
    "plan_batch",
    "size_warning",
    "split_bank_sound",
    "tool_path_argument",
    "vorbis_header_refusal",
    "wsources_xml",
    "wwise_console_commands",
]
