"""What the host application hands Motion & Combat: services the studio does not own.

The studio runs standalone (`scripts/placement_studio.py`) and embedded in CDMW. Embedded,
CDMW's Archive Browser owns the action chart index, the Animation speed page and the shared
Wwise names; it passes them in here, so nothing under `tools/placement_studio` imports the
Archive Browser. Standalone, every field is None and the pages that need them say so.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional


@dataclass(slots=True)
class MotionServices:
    #: () -> (speed workspace, its Animation speed page), built on first use; None standalone.
    speed_page: Optional[Callable[[], tuple]] = None
    #: () -> reader of shipped chart bytes by path (reads archives; called when saving).
    chart_reader: Optional[Callable[[], Callable[[str], Optional[bytes]]]] = None
    #: () -> the shared `MotionModDraft` that Moves & Speed fills and Your mod saves.
    draft: Optional[Callable[[], object]] = None
    #: (chart path, clip) -> a job for a worker thread that returns the clip's
    #: `combat_sound_service.SoundCue`s in that chart, with Wwise names. Called on the UI thread.
    sound_cues: Optional[Callable[[str, str], Callable[[], tuple]]] = None
    #: path -> a worker job returning the shipped bytes of any archive file (charts, .pab, blends).
    read_file: Optional[Callable[[str], Callable[[], Optional[bytes]]]] = None
    #: () -> a worker job returning the shared `WwiseNameIndex` (or None).
    sound_names: Optional[Callable[[], Callable[[], object]]] = None
    #: () -> a worker job returning every chart with its skeleton (`chart_rig_service`).
    chart_catalog: Optional[Callable[[], Callable[[], tuple]]] = None
    #: event key -> a worker job decoding that sound event to a WAV (`AuditionResult`).
    audition: Optional[Callable[[int], Callable[[], object]]] = None
    #: () -> worker-safe job returning shipped chart reader (captures Qt state on UI thread).
    chart_reader_job: Optional[Callable[[], Callable[[], Callable[[str], Optional[bytes]]]]] = None
    #: Target PAA -> cancellable job listing blend spaces and chart animation rows.
    clip_blend_uses: Optional[Callable[[str], Callable]] = None


__all__ = ["MotionServices"]
