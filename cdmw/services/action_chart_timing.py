"""Read-only comparisons between an action chart row, blend phase marks and motion clips."""

from __future__ import annotations

import math
import struct
import threading
from dataclasses import dataclass
from typing import Mapping

from cdmw.core.action_chart_binary import ActionChart, NO_INDEX
from cdmw.domain.cancellation import raise_if_cancelled

# The phase table stores ticks at 30 Hz. A chart value is a float32 often rounded
# to four decimals in the editor (e.g. 2.5333 for tick 76).
TICK_RATE = 30
TIME_EPSILON = 0.0001
BLEND_ROOT = "character/binary/motionblending/"


def blend_path(name: str) -> str:
    path = name.replace("\\", "/").strip().strip("/").lower()
    return path if not path or path.startswith("character/") else BLEND_ROOT + path


@dataclass(frozen=True)
class BlendWindow:
    path: str
    end: float
    speed_end: float | None

    def mismatches(self, phase_end: float | None) -> tuple[str, ...]:
        """An unset chart end uses a fallback. An absent or open speed window has no known tail."""
        if self.end < 0 or not math.isfinite(self.end):
            return ()
        issues = []
        if phase_end is not None:
            if self.end > phase_end + TIME_EPSILON:
                issues.append("stall")
            elif self.end < phase_end - TIME_EPSILON:
                issues.append("cutoff")
        if self.speed_end is not None and self.end > self.speed_end + TIME_EPSILON:
            issues.append("speed")
        return tuple(issues)


def blend_window(chart: ActionChart, data: bytes, index: int, *,
                 pending: Mapping[tuple[str, int, int], float] | None = None,
                 blend: str | None = None) -> BlendWindow | None:
    animation = chart.animations[index]
    if blend is None:
        if animation.blend_index == NO_INDEX:
            return None
        blend = chart.blend_name(animation)
    path = blend_path(blend)
    if not path:
        return None
    values = pending or {}
    end = values.get(("animation.end_time", index, 0), animation.end_time)
    array = animation.array("animationSpeedInfoArray")
    ends = []
    for item in range(array.count):
        stored, = struct.unpack_from("<f", data, array.offset + item * array.width + 4)
        value = values.get(("speed.end_time", index, item), stored)
        if not math.isfinite(value) or value < 0:
            return BlendWindow(path, end, None)
        ends.append(value)
    return BlendWindow(path, end, max(ends, default=None))


def phase_end(marks, edits=(), *, index: int = 0) -> float | None:
    """Preview queued phase cells without changing the shipped table or invoking the writer."""
    if len(marks) < 2:
        return None
    ticks = list(marks)
    try:
        for edit in edits:
            if (edit["owner"] == "MotionPhaseInfo" and edit["member"] == "_phases"
                    and int(edit["index"]) == index):
                element = int(edit["element"])
                if not 0 <= element < len(ticks):
                    return None
                ticks[element] = int(edit["value"])
    except (KeyError, ValueError, TypeError, OverflowError):
        return None  # An invalid restored draft is diagnosed by the writer, never by opening a row.
    if ticks[0] < 0 or ticks[-1] > 65535 or any(a > b for a, b in zip(ticks, ticks[1:])):
        return None
    return ticks[-1] / TICK_RATE


def clip_durations(clips, read, cancelled) -> dict[str, float]:
    """Optional archive lookups on the blend reader's worker. A missing clip cannot disable editing."""
    from tools.paa_motion.format import parse_paa
    from tools.paa_motion.timing import duration_seconds

    result = {}
    for path in dict.fromkeys(clips):
        if cancelled():
            break
        try:
            data = read(path)
            if data and not cancelled():
                result[path] = duration_seconds(parse_paa(data, name=path.rsplit("/", 1)[-1]))
        except (ValueError, OSError, RuntimeError, struct.error):
            continue
    return result


_REFERENCES_LOCK = threading.Lock()
_REFERENCES_CACHE = None


def _blend_references(index, read, stop_event):
    """Build the reverse index only on demand. A new archive snapshot invalidates it."""
    from tools.placement_studio.motionblending import decode

    global _REFERENCES_CACHE
    with _REFERENCES_LOCK:
        if _REFERENCES_CACHE is not None and _REFERENCES_CACHE[0] is index:
            return _REFERENCES_CACHE[1]
    uses = {}
    for path in index.paths_by_extension.get(".motionblending", ()):
        raise_if_cancelled(stop_event)
        entry = index.entry_for_path(path)
        if entry is None:
            continue
        try:
            data = read(entry)
            clips = decode(data, path=path).clips
        except (ValueError, OSError, struct.error):
            continue
        for clip in dict.fromkeys(clips):
            uses.setdefault(clip, []).append(blend_path(path))
    raise_if_cancelled(stop_event)
    with _REFERENCES_LOCK:
        _REFERENCES_CACHE = index, uses
    return uses


def clip_blend_uses(index, clip, read, *, stop_event=None):
    """All readable spaces using this exact clip, including alternatives and spaces with no chart."""
    from cdmw.services.action_chart_edit_service import CLIP_ROOT
    from cdmw.services.chart_scan_cache import cached_chart_scan

    raise_if_cancelled(stop_event)
    path = clip.replace("\\", "/").strip("/").lower()
    if not path.startswith("character/"):
        path = CLIP_ROOT + path
    spaces = _blend_references(index, read, stop_event).get(path, ())
    if not spaces:
        return ()
    rows = cached_chart_scan(index, read, stop_event=stop_event).blend_rows
    return tuple((space, rows.get(space, ())) for space in spaces)
