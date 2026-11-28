"""Wwise names for the sound events of action charts, for Motion & Combat and the Action Chart Editor.

Sound events (`SoundEvent`, `VoiceSound`, `KillSound`) carry Pearl Abyss keys of `.pasound`
records at the offsets `FRAME_EVENT_SOUND_KEYS` lists. The names come from the process-wide
`SHARED_WWISE_NAME_INDEX` that Browse Archives, Audio & Voiceover and the Sound Bank Editor
already share, so no tool decodes `.pasound` twice.

Building the index reads archives: call `sound_names_for_lookup` off the UI thread. On the UI
thread use `current_wwise_name_index()` only, which never reads anything.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import threading
from typing import Callable, Iterable, Mapping, Optional, Sequence

from cdmw.core.action_chart_binary import (
    FRAME_EVENT_SOUND_KEYS,
    ActionChart,
    ActionChartError,
    event_sound_keys,
    frame_event_at,
)
from cdmw.core.archive_wwise_pasound import (
    WwiseNameIndex,
    current_wwise_name_index,
    entry_lookup_from_entries,
    wwise_name_index_for_archives,
)

SOUND_EVENT_KINDS = frozenset(FRAME_EVENT_SOUND_KEYS)
_AUDIO_SCAN_LOCK = threading.Lock()
_AUDIO_SCAN_CACHE: dict[str, dict[str, tuple[object, ...]]] = {}


def _mapping_has_pasound(mapping: Mapping[str, Sequence[object]] | None) -> bool:
    if not mapping:
        return False
    return any(key.endswith(".pasound") or key.startswith("sound/") for key in mapping)


def resident_entry_lookup(catalogue) -> Callable[[str], Sequence[object]]:
    """Normalized path lookup backed directly by `ResidentArchiveIndex.by_path`."""

    by_path = getattr(catalogue, "by_path", None) or {}

    def lookup(path: str) -> Sequence[object]:
        normalized = str(path or "").replace("\\", "/").strip().strip("/").lower()
        if not normalized:
            return ()
        rows = by_path.get(normalized)
        return tuple(rows) if rows else ()

    return lookup


def audio_mapping_with_fallback(
    root: Path | str | None,
    entries_mapping: Mapping[str, Sequence[object]] | None = None,
    *,
    resident_source=None,
) -> dict[str, Sequence[object]]:
    """Return ``entries_mapping`` if it already holds sound entries, else scan audio archives once per game root."""

    if _mapping_has_pasound(entries_mapping):
        return dict(entries_mapping)  # type: ignore[arg-type]
    if not root:
        return dict(entries_mapping or {})
    root_path = Path(str(root).strip())
    if not str(root_path) or not root_path.is_dir():
        return dict(entries_mapping or {})
    cache_key = str(root_path.resolve()).casefold()
    with _AUDIO_SCAN_LOCK:
        cached = _AUDIO_SCAN_CACHE.get(cache_key)
    if cached is not None:
        return cached
    try:
        from cdmw.services.audio_studio_service import scan_audio_archive_entries

        scanned, _flat = scan_audio_archive_entries(root_path, resident_source=resident_source)
    except Exception:  # noqa: BLE001 - missing or unreadable archives leave names empty
        return dict(entries_mapping or {})
    with _AUDIO_SCAN_LOCK:
        _AUDIO_SCAN_CACHE[cache_key] = scanned
    return scanned


def sound_names_with_fallback(
    root: Path | str | None,
    entries_mapping: Mapping[str, Sequence[object]] | None = None,
    *,
    resident_source=None,
) -> Optional[WwiseNameIndex]:
    """Resolve `.pasound` names via mapping, direct resident lookup, scanned game root, or shared index."""

    from cdmw.core.archive_wwise_pasound import entry_lookup_from_mapping

    if not _mapping_has_pasound(entries_mapping) and resident_source is not None and root:
        root_path = Path(str(root).strip())
        if str(root_path) and root_path.is_dir():
            try:
                catalogue = resident_source.open(package_root=root_path)
            except Exception:  # noqa: BLE001 - fall back to audio mapping scan on stale/unreadable source
                catalogue = None
            if catalogue is not None and hasattr(catalogue, "by_path"):
                names = sound_names_for_lookup(resident_entry_lookup(catalogue))
                return names if names is not None else current_wwise_name_index()

    mapping = audio_mapping_with_fallback(root, entries_mapping, resident_source=resident_source)
    names = sound_names_for_lookup(entry_lookup_from_mapping(mapping))
    return names if names is not None else current_wwise_name_index()


@dataclass(frozen=True, slots=True)
class SoundCue:
    """One sound event of one animation, with its Wwise names."""

    animation: int
    item: int
    kind: int
    kind_name: str
    begin: float
    end: float
    #: (role, key, name or "") for every nonzero key, in `FRAME_EVENT_SOUND_KEYS` order.
    keys: tuple[tuple[str, int, str], ...]

    @property
    def event_key(self) -> int:
        """The key of the Wwise event the cue plays (SoundEvent) or stops (KillSound); 0 for voice."""

        return next((key for role, key, _name in self.keys if role == "event"), 0)

    @property
    def label(self) -> str:
        """What a person reads on a bar: the event name, else the voice switch, else the key in hex."""

        for wanted in ("event", "switch"):
            for role, key, name in self.keys:
                if role == wanted:
                    return name or f"0x{key:08X}"
        if self.keys:
            role, key, name = self.keys[0]
            return name or f"0x{key:08X}"
        return self.kind_name


def sound_names_for_lookup(lookup: Callable[[str], Sequence[object]]) -> Optional[WwiseNameIndex]:
    """The shared index for the archives `lookup` reaches, or None; never raises (names are an aid)."""

    try:
        return wwise_name_index_for_archives(lookup)
    except Exception:  # noqa: BLE001 - a missing or bad .pasound leaves keys unnamed, nothing else
        return None


def sound_names_for_entries(entries: Iterable[object]) -> Optional[WwiseNameIndex]:
    """Like `sound_names_for_lookup`, from a flat listing of archive entries (worker thread only)."""

    return sound_names_for_lookup(entry_lookup_from_entries(entries))


def current_sound_names() -> Optional[WwiseNameIndex]:
    """The index if some tool already built it; safe on the UI thread."""

    return current_wwise_name_index()


def chart_sound_cues(
    chart: ActionChart,
    data: bytes,
    names: Optional[WwiseNameIndex] = None,
    *,
    animation: Optional[int] = None,
) -> tuple[SoundCue, ...]:
    """Every sound cue of one animation (or of all), in instance order."""

    lookup = getattr(names, "name_for_key", None)
    animations = chart.animations if animation is None else (chart.animations[animation],)
    cues = []
    for info in animations:
        for item, ref in enumerate(info.events):
            try:
                event = frame_event_at(chart, data, ref)
            except (ActionChartError, IndexError, ValueError):
                continue
            if event.kind not in SOUND_EVENT_KINDS:
                continue
            keys = tuple((key.role, key.key, lookup(key.key) if callable(lookup) else "")
                         for key in event_sound_keys(data, event))
            cues.append(SoundCue(info.index, item, event.kind, event.kind_name, ref.begin, ref.end, keys))
    return tuple(cues)


def clip_sound_cues(data: bytes, path: str, clip: str, names: Optional[WwiseNameIndex] = None) -> tuple[SoundCue, ...]:
    """The sound cues of every animation of chart ``path`` that plays ``clip`` (a move)."""

    from cdmw.services.action_chart_edit_service import load_editable_chart

    chart = load_editable_chart(data, path)
    wanted = clip.replace("\\", "/").lower()
    found = []
    for animation in chart.animations:
        if chart.clip_name(animation).replace("\\", "/").lower() == wanted:
            found.extend(chart_sound_cues(chart, data, names, animation=animation.index))
    return tuple(found)


class AuditionUnavailable(ValueError):
    """Why a sound event cannot be played here; said on the Play button."""


def audition_sound_event(lookup, names: Optional[WwiseNameIndex], event_key: int, cache_dir, *,
                         language: str = "english(us)", stop_event=None):
    """Decode the first playable sound a Wwise event reaches to a cached WAV (worker thread).

    event key -> `.pasound` event -> the bank it is built into -> that event's tree in the
    bank -> its first playable media -> Audio & Voiceover's audition decode. Raises
    `AuditionUnavailable` with a plain reason when any step finds nothing. A random or switch
    container plays its first child; that is an audition, not what the game picks.
    """

    from cdmw.services.audio_studio_service import (
        LOCALIZED_BANK_FOLDERS,
        AudioStudioError,
        audition_request_for_media,
        decode_audition,
        load_bank_view,
    )

    if names is None:
        raise AuditionUnavailable("The game's sound names (.pasound) are not read yet.")
    if not event_key:
        raise AuditionUnavailable("This sound event names no Wwise event (a voice switch plays per speaker).")
    found = names.event_for_key(event_key)
    if found is None:
        raise AuditionUnavailable(f"No .pasound event has the key 0x{event_key:08X}.")
    root, event = found
    bank = names.bank_for_key(event.bank_key, root=root)
    if bank is None:
        raise AuditionUnavailable(f"{event.name} names no bank the .pasound lists.")
    folders = [language] + [item for item in LOCALIZED_BANK_FOLDERS if item != language]
    candidates = ([f"{root}/windows/{folder}/{bank.file_name}" for folder in folders] if bank.localized
                  else [f"{root}/windows/{bank.file_name}"])
    path = next((candidate for candidate in candidates if lookup(candidate)), "")
    if not path:
        raise AuditionUnavailable(f"The archives hold no {bank.file_name} for {event.name}.")
    try:
        view = load_bank_view(lookup, path, names, stop_event=stop_event)
        node = next((item for item in view.tree.events if item.object_id == event.short_id), None)
        if node is None:
            raise AuditionUnavailable(f"{bank.name} has no event {event.name}.")
        media = next((item.media for item in node.walk() if item.media is not None and item.media.playable), None)
        if media is None:
            raise AuditionUnavailable(f"{event.name} reaches no sound CDMW can play.")
        request = audition_request_for_media(path, media, view.embedded_media, lookup)
        return decode_audition(lookup, request, cache_dir, stop_event=stop_event)
    except AudioStudioError as exc:
        raise AuditionUnavailable(str(exc)) from None


__all__ = [
    "AuditionUnavailable",
    "SOUND_EVENT_KINDS",
    "SoundCue",
    "audio_mapping_with_fallback",
    "audition_sound_event",
    "chart_sound_cues",
    "clip_sound_cues",
    "current_sound_names",
    "sound_names_for_entries",
    "sound_names_for_lookup",
    "sound_names_with_fallback",
]
