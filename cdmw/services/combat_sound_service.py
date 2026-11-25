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
from typing import Callable, Iterable, Optional, Sequence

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


__all__ = [
    "SOUND_EVENT_KINDS",
    "clip_sound_cues",
    "SoundCue",
    "chart_sound_cues",
    "current_sound_names",
    "sound_names_for_entries",
    "sound_names_for_lookup",
]
