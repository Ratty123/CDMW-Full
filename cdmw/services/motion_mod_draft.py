"""Motion & Combat's unsaved work: the chart edits waiting to go into one "Your mod" export.

Animation speed (Moves & Speed) adds a set here instead of writing its own mod; Your mod lists
every set, composes their chart edits with the carry and clip changes onto the same files and
writes one DMM loose mod (`tools/placement_studio/save_mod.py`). The draft is a small JSON
file in the app's workspace folder, rewritten atomically on every change, so the queue
survives a restart or a crash. It holds factors and paths only, never game bytes.

No Qt here: listeners are plain callables, called on the thread that changed the draft (the
UI thread in the app).
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Mapping, Optional, Sequence

from cdmw.services.animation_speed_service import SpeedFactors, SpeedTuningError

DRAFT_SCHEMA = 1
DRAFT_FILE_NAME = "motion_combat_draft.json"


@dataclass(frozen=True, slots=True)
class SpeedDraftEntry:
    """One set's factors waiting for Your mod, with the linked charts that take its moves' factors."""

    path: str
    label: str
    factors: SpeedFactors
    linked: tuple[str, ...] = ()

    def to_data(self) -> dict[str, object]:
        return {"path": self.path, "label": self.label, "factors": self.factors.to_data(),
                "linked": list(self.linked)}

    @classmethod
    def from_data(cls, value: object) -> "SpeedDraftEntry":
        if not isinstance(value, Mapping) or not str(value.get("path") or "").strip():
            raise SpeedTuningError("A speed draft entry needs a path.")
        linked = value.get("linked") or ()
        if isinstance(linked, str) or not isinstance(linked, (list, tuple)):
            raise SpeedTuningError("A speed draft entry's linked charts must be a list.")
        return cls(str(value["path"]).strip(), str(value.get("label") or value["path"]),
                   SpeedFactors.from_data(value.get("factors") or {}),
                   tuple(str(item) for item in linked if str(item).strip()))


@dataclass(slots=True)
class MotionModDraft:
    """The queue, keyed by chart path (lower case); `path` is where it is kept, or None in memory."""

    path: Optional[Path] = None
    speed: dict[str, SpeedDraftEntry] = field(default_factory=dict)
    saved_at: float = 0.0
    #: What `load` could not read, for the page to say; the bad file is left where it was.
    load_error: str = ""
    _listeners: list = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    # --- listeners ---------------------------------------------------------------------

    def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call `listener()` after every change; returns the unsubscribe function."""

        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    def _changed(self) -> None:
        self.save()
        for listener in list(self._listeners):
            try:
                listener()
            except RuntimeError:
                # A Qt listener whose widget was deleted; the next change drops it again.
                self._listeners.remove(listener)

    # --- speed sets ---------------------------------------------------------------------

    def speed_entries(self) -> tuple[SpeedDraftEntry, ...]:
        return tuple(sorted(self.speed.values(), key=lambda entry: entry.label.lower()))

    def set_speed(self, path: str, label: str, factors: SpeedFactors, linked: Sequence[str] = ()) -> None:
        """Queue (or replace) a set; a set back at 1x everywhere leaves the queue."""

        key = str(path).replace("\\", "/").strip("/").lower()
        if factors.is_identity:
            if self.speed.pop(key, None) is not None:
                self._changed()
            return
        self.speed[key] = SpeedDraftEntry(str(path), str(label or path), factors,
                                          tuple(dict.fromkeys(str(item) for item in linked)))
        self._changed()

    def remove_speed(self, paths: Sequence[str]) -> None:
        removed = False
        for path in paths:
            removed = self.speed.pop(str(path).replace("\\", "/").strip("/").lower(), None) is not None or removed
        if removed:
            self._changed()

    def clear(self) -> None:
        if self.speed:
            self.speed.clear()
            self._changed()

    @property
    def empty(self) -> bool:
        return not self.speed

    # --- persistence --------------------------------------------------------------------

    def to_data(self) -> dict[str, object]:
        return {"schema": DRAFT_SCHEMA, "saved_at": self.saved_at,
                "speed": [entry.to_data() for entry in self.speed_entries()]}

    def save(self) -> None:
        if self.path is None:
            return
        from cdmw.core.atomic_file import atomic_write_text

        with self._lock:
            self.saved_at = time.time()
            if not self.speed:
                try:
                    self.path.unlink()
                except FileNotFoundError:
                    pass
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(self.path, json.dumps(self.to_data(), indent=2) + "\n", durable=False)

    @classmethod
    def load(cls, path: Path | str) -> "MotionModDraft":
        """The draft at `path`; a missing file is an empty draft, a bad one is reported and kept."""

        draft = cls(Path(path))
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return draft
        except (OSError, ValueError) as exc:
            draft.load_error = f"The saved Motion & Combat draft could not be read: {exc}"
            draft.path = None  # never overwrite a file we could not read
            return draft
        if not isinstance(data, Mapping) or int(data.get("schema", 0) or 0) != DRAFT_SCHEMA:
            draft.load_error = "The saved Motion & Combat draft was written by another version and was left as it is."
            draft.path = None
            return draft
        problems = []
        for value in data.get("speed") or ():
            try:
                entry = SpeedDraftEntry.from_data(value)
            except (SpeedTuningError, TypeError, ValueError) as exc:
                problems.append(str(exc))
                continue
            draft.speed[entry.path.replace("\\", "/").strip("/").lower()] = entry
        draft.saved_at = float(data.get("saved_at") or 0.0)
        if problems:
            draft.load_error = "Some saved speed changes could not be restored: " + "; ".join(problems[:3])
        return draft


_SHARED: dict[str, MotionModDraft] = {}
_SHARED_LOCK = threading.Lock()


def default_draft_path() -> Path:
    from cdmw.app.app_folder import workspace_folder

    return workspace_folder() / "motion_combat" / DRAFT_FILE_NAME


def motion_mod_draft(path: Optional[Path | str] = None) -> MotionModDraft:
    """The one draft per draft file in this process (Moves & Speed and Your mod share it)."""

    target = Path(path) if path is not None else default_draft_path()
    key = str(target).casefold()
    with _SHARED_LOCK:
        draft = _SHARED.get(key)
        if draft is None:
            draft = _SHARED[key] = MotionModDraft.load(target)
        return draft


def forget_shared_drafts() -> None:
    """Tests: drop the process-wide drafts."""

    with _SHARED_LOCK:
        _SHARED.clear()


__all__ = [
    "DRAFT_FILE_NAME",
    "MotionModDraft",
    "SpeedDraftEntry",
    "default_draft_path",
    "forget_shared_drafts",
    "motion_mod_draft",
]
