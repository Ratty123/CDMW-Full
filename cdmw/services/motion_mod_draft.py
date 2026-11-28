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
from uuid import uuid4

from cdmw.services.animation_speed_service import SpeedFactors, SpeedTuningError

DRAFT_SCHEMA = 1
DRAFT_FILE_NAME = "motion_combat_draft.json"
#: Kinds of combat edit a draft keeps: a chart value (`ChartValueEdit`), an event field (`EventEdit`)
#: or a structural edit (insert, duplicate or delete a frame event or a window).
COMBAT_EDIT_TYPES = ("value", "event", "structure", "resource")
STRUCTURE_OPS = ("insert_event", "duplicate_event", "delete_event", "insert_window", "duplicate_window",
                 "delete_window")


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


def check_combat_edit(value: object) -> dict:
    """A combat edit as plain data, checked for shape (the chart checks the values when it is saved)."""

    if not isinstance(value, Mapping) or value.get("type") not in COMBAT_EDIT_TYPES:
        raise SpeedTuningError("A combat edit needs a type: value, event, structure or resource.")
    if value["type"] == "resource":
        out: dict[str, object] = {"type": "resource", "animation": int(value.get("animation", 0))}
        if value.get("clip") is not None:
            clip = str(value["clip"]).strip()
            if not clip:
                raise SpeedTuningError("A resource edit's clip cannot be empty.")
            out["clip"] = clip
        if value.get("blend") is not None:
            out["blend"] = str(value["blend"])
        if "clip" not in out and "blend" not in out:
            raise SpeedTuningError("A resource edit needs a clip or blend path.")
        return out
    if value["type"] == "structure":
        op = str(value.get("op") or "")
        if op not in STRUCTURE_OPS:
            raise SpeedTuningError(f"A structural edit's op is one of {', '.join(STRUCTURE_OPS)}.")
        out = {"type": "structure", "op": op, "animation": int(value.get("animation", 0)),
               "item": int(value.get("item", 0))}
        if "window" in op:
            out["window"] = str(value.get("window") or "")
        for key in ("source_animation", "source_item"):
            if key in value:
                out[key] = int(value[key])
        for key in ("begin", "end", "start"):
            if value.get(key) is not None:
                out[key] = float(value[key])
        return out
    out = {"type": value["type"], "field": str(value.get("field") or ""), "value": value.get("value"),
           "animation": int(value.get("animation", 0))}
    if not out["field"]:
        raise SpeedTuningError("A combat edit needs a field.")
    if value["type"] == "value":
        out["item"] = int(value.get("item", 0))
        if value.get("batch") is not None and str(value.get("batch")).strip():
            out["batch"] = str(value["batch"])
    else:
        out["event"] = int(value.get("event", 0))
        out["only_this"] = bool(value.get("only_this", True))
    if isinstance(out["value"], bool) or not isinstance(out["value"], (int, float, str)):
        raise SpeedTuningError("A combat edit's value must be a number or a name.")
    return out


@dataclass(frozen=True, slots=True)
class CombatDraftEntry:
    """Timeline and inspector edits to one chart, in the order they were made."""

    path: str
    label: str
    edits: tuple[dict, ...]

    def to_data(self) -> dict[str, object]:
        return {"path": self.path, "label": self.label, "edits": [dict(edit) for edit in self.edits]}

    @classmethod
    def from_data(cls, value: object) -> "CombatDraftEntry":
        if not isinstance(value, Mapping) or not str(value.get("path") or "").strip():
            raise SpeedTuningError("A combat draft entry needs a path.")
        edits = value.get("edits") or ()
        if not isinstance(edits, (list, tuple)):
            raise SpeedTuningError("A combat draft entry's edits must be a list.")
        return cls(str(value["path"]).strip(), str(value.get("label") or value["path"]),
                   tuple(check_combat_edit(item) for item in edits))


def _key(path: str) -> str:
    return str(path).replace("\\", "/").strip("/").lower()


_PAIRED_FIELDS = {
    "event.begin": "event.end",
    "event.end": "event.begin",
    "speed.start_time": "speed.end_time",
    "speed.end_time": "speed.start_time",
    "just_time.start_time": "just_time.end_time",
    "just_time.end_time": "just_time.start_time",
    "frame_tag.start_time": "frame_tag.end_time",
    "frame_tag.end_time": "frame_tag.start_time",
    "on_hit.start_time": "on_hit.end_time",
    "on_hit.end_time": "on_hit.start_time",
    "move_speed.start_time": "move_speed.end_time",
    "move_speed.end_time": "move_speed.start_time",
    "animation.start_time": "animation.end_time",
    "animation.end_time": "animation.start_time",
}


def _coalesce_combat_edits(held: Sequence[dict], checked_list: Sequence[dict]) -> tuple[dict, ...]:
    out = tuple(held)
    for checked in checked_list:
        if checked["type"] != "structure":
            checked_batch = checked.get("batch")
            anim_id = int(checked.get("animation", 0))
            field_name = str(checked.get("field") or "")
            is_event_order_sensitive = checked["type"] == "event" or field_name.startswith("event.")
            last = max(
                (
                    i
                    for i, item in enumerate(out)
                    if item["type"] == "structure"
                    or (
                        is_event_order_sensitive
                        and item["type"] == "value"
                        and str(item.get("field") or "") == "event.begin"
                        and int(item.get("animation", 0)) == anim_id
                        and (not checked_batch or item.get("batch") != checked_batch)
                    )
                ),
                default=-1,
            )
            target = {k: v for k, v in checked.items() if k not in ("value", "only_this", "batch")}
            tail = out[last + 1:]
            sibling_field = _PAIRED_FIELDS.get(field_name) if checked["type"] == "value" else None
            if sibling_field and not checked_batch:
                pos = next((i for i, item in enumerate(tail)
                            if {k: v for k, v in item.items() if k not in ("value", "only_this", "batch")} == target), None)
                sibling_target = {**target, "field": sibling_field}
                has_sibling = any(
                    {k: v for k, v in item.items() if k not in ("value", "only_this", "batch")} == sibling_target
                    for item in tail
                )
                if pos is not None and has_sibling:
                    out = out[:last + 1 + pos] + (checked,) + out[last + 1 + pos + 1:]
                    continue
            out = out[:last + 1] + tuple(
                item
                for item in tail
                if {k: v for k, v in item.items() if k not in ("value", "only_this", "batch")} != target
            )
        out = out + (checked,)
    return out


@dataclass(frozen=True, slots=True)
class BlendDraftEntry:
    """Value edits to one `.motionblending`: dicts of owner, member, index, element and value."""

    path: str
    label: str
    edits: tuple[dict, ...]

    def to_data(self) -> dict[str, object]:
        return {"path": self.path, "label": self.label, "edits": [dict(edit) for edit in self.edits]}

    @classmethod
    def from_data(cls, value: object) -> "BlendDraftEntry":
        if not isinstance(value, Mapping) or not str(value.get("path") or "").endswith(".motionblending"):
            raise SpeedTuningError("A blend draft entry needs a .motionblending path.")
        return cls(str(value["path"]), str(value.get("label") or value["path"]),
                   tuple(check_blend_edit(item) for item in value.get("edits") or ()))


def check_blend_edit(value: object) -> dict:
    if not isinstance(value, Mapping) or not value.get("owner") or not value.get("member"):
        raise SpeedTuningError("A blend edit needs owner, member and value.")
    if not isinstance(value.get("value"), (bool, int, float)):
        raise SpeedTuningError("A blend edit's value must be a number or true/false.")
    return {"owner": str(value["owner"]), "member": str(value["member"]), "value": value["value"],
            "index": int(value.get("index", 0)), "element": int(value.get("element", 0))}


@dataclass(slots=True)
class MotionModDraft:
    """The queue, keyed by chart path (lower case); `path` is where it is kept, or None in memory."""

    path: Optional[Path] = None
    speed: dict[str, SpeedDraftEntry] = field(default_factory=dict)
    combat: dict[str, CombatDraftEntry] = field(default_factory=dict)
    blend: dict[str, BlendDraftEntry] = field(default_factory=dict)
    saved_at: float = 0.0
    #: What `load` could not read, for the page to say; the bad file is left where it was.
    load_error: str = ""
    _listeners: list = field(default_factory=list)
    _lock: threading.RLock = field(default_factory=threading.RLock)
    _revision: int = 0

    @property
    def revision(self) -> int:
        with self._lock:
            return self._revision

    # --- listeners ---------------------------------------------------------------------

    def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call `listener()` after every change; returns the unsubscribe function."""

        with self._lock:
            self._listeners.append(listener)

        def unsubscribe() -> None:
            with self._lock:
                if listener in self._listeners:
                    self._listeners.remove(listener)

        return unsubscribe

    def _snapshot_locked(self) -> tuple[dict, dict, dict, int]:
        return (dict(self.speed), dict(self.combat), dict(self.blend), self._revision)

    def _commit_locked(self, backup: Optional[tuple[dict, dict, dict, int]] = None) -> list[Callable[[], None]]:
        prev_rev = self._revision
        self._revision += 1
        try:
            self.save()
        except OSError:
            if backup is not None:
                speed, combat, blend, prev_rev = backup
                self.speed.clear()
                self.speed.update(speed)
                self.combat.clear()
                self.combat.update(combat)
                self.blend.clear()
                self.blend.update(blend)
            self._revision = prev_rev
            raise
        return list(self._listeners)

    def _notify_listeners(self, listeners: Sequence[Callable[[], None]]) -> None:
        for listener in listeners:
            try:
                listener()
            except RuntimeError:
                # A Qt listener whose widget was deleted; the next change drops it again.
                with self._lock:
                    if listener in self._listeners:
                        self._listeners.remove(listener)

    # --- speed sets ---------------------------------------------------------------------

    def speed_entries(self) -> tuple[SpeedDraftEntry, ...]:
        with self._lock:
            return tuple(sorted(self.speed.values(), key=lambda entry: entry.label.lower()))

    def set_speed(self, path: str, label: str, factors: SpeedFactors, linked: Sequence[str] = ()) -> None:
        """Queue (or replace) a set; a set back at 1x everywhere leaves the queue."""

        key = str(path).replace("\\", "/").strip("/").lower()
        listeners: list[Callable[[], None]] = []
        with self._lock:
            backup = self._snapshot_locked()
            if factors.is_identity:
                if self.speed.pop(key, None) is not None:
                    listeners = self._commit_locked(backup)
            else:
                self.speed[key] = SpeedDraftEntry(str(path), str(label or path), factors,
                                                  tuple(dict.fromkeys(str(item) for item in linked)))
                listeners = self._commit_locked(backup)
        if listeners:
            self._notify_listeners(listeners)

    def remove_speed(self, paths: Sequence[str]) -> None:
        listeners: list[Callable[[], None]] = []
        with self._lock:
            backup = self._snapshot_locked()
            removed = False
            for path in paths:
                removed = self.speed.pop(str(path).replace("\\", "/").strip("/").lower(), None) is not None or removed
            if removed:
                listeners = self._commit_locked(backup)
        if listeners:
            self._notify_listeners(listeners)

    # --- combat edits -------------------------------------------------------------------

    def combat_entries(self) -> tuple[CombatDraftEntry, ...]:
        with self._lock:
            return tuple(sorted(self.combat.values(), key=lambda entry: entry.label.lower()))

    def preview_combat_edits(self, path: str, label: str, edits: Sequence[Mapping[str, object]]) -> CombatDraftEntry:
        """Return the resulting `CombatDraftEntry` for ``edits`` without mutating or saving."""

        checked_list = [check_combat_edit(edit) for edit in edits]
        with self._lock:
            entry = self.combat.get(_key(path))
            held = tuple(entry.edits) if entry else ()
        return CombatDraftEntry(str(path), str(label or path), _coalesce_combat_edits(held, checked_list))

    def add_combat_edit(self, path: str, label: str, edit: Mapping[str, object]) -> None:
        """Queue one edit; a later edit of the same field and target replaces the earlier one."""

        self.add_combat_edits(path, label, (edit,))

    def add_combat_edits(self, path: str, label: str, edits: Sequence[Mapping[str, object]]) -> None:
        """Queue a batch of combat edits atomically as a single draft change."""

        checked_list = [check_combat_edit(edit) for edit in edits]
        if not checked_list:
            return
        if len(checked_list) > 1 and not all(item["type"] == "structure" for item in checked_list):
            if not any(item.get("batch") for item in checked_list if item["type"] == "value"):
                batch_id = f"b-{uuid4().hex[:8]}"
                checked_list = [
                    ({**item, "batch": batch_id} if item["type"] == "value" else item)
                    for item in checked_list
                ]
        with self._lock:
            backup = self._snapshot_locked()
            entry = self.combat.get(_key(path))
            held = _coalesce_combat_edits(tuple(entry.edits) if entry else (), checked_list)
            self.combat[_key(path)] = CombatDraftEntry(str(path), str(label or path), held)
            listeners = self._commit_locked(backup)
        self._notify_listeners(listeners)

    def peek_last_combat_batch(self, path: str) -> tuple[dict, ...]:
        """Return the trailing atomic combat edit (or multi-edit batch) for ``path``."""

        with self._lock:
            entry = self.combat.get(_key(path))
            if entry is None or not entry.edits:
                return ()
            batch = entry.edits[-1].get("batch")
            if not batch:
                return (dict(entry.edits[-1]),)
            count = 0
            for item in reversed(entry.edits):
                if item.get("batch") == batch:
                    count += 1
                else:
                    break
            return tuple(dict(item) for item in entry.edits[-count:])

    def undo_combat_edit(self, path: str) -> bool:
        """Drop the latest combat edit (or batch) of ``path``; False when there is none."""

        listeners: list[Callable[[], None]] = []
        with self._lock:
            backup = self._snapshot_locked()
            entry = self.combat.get(_key(path))
            if entry is None or not entry.edits:
                return False
            batch = entry.edits[-1].get("batch")
            drop = 1
            if batch:
                drop = 0
                for item in reversed(entry.edits):
                    if item.get("batch") == batch:
                        drop += 1
                    else:
                        break
            remaining = entry.edits[:-drop]
            if not remaining:
                del self.combat[_key(path)]
            else:
                self.combat[_key(path)] = CombatDraftEntry(entry.path, entry.label, remaining)
            listeners = self._commit_locked(backup)
        self._notify_listeners(listeners)
        return True

    def remove_combat(self, paths: Sequence[str]) -> None:
        listeners: list[Callable[[], None]] = []
        with self._lock:
            backup = self._snapshot_locked()
            removed = False
            for path in paths:
                removed = self.combat.pop(_key(path), None) is not None or removed
            if removed:
                listeners = self._commit_locked(backup)
        if listeners:
            self._notify_listeners(listeners)

    # --- blend spaces ------------------------------------------------------------------

    def blend_entries(self) -> tuple[BlendDraftEntry, ...]:
        with self._lock:
            return tuple(sorted(self.blend.values(), key=lambda entry: entry.path.lower()))

    def add_blend_edit(self, path: str, label: str, edit: Mapping[str, object]) -> None:
        checked = check_blend_edit(edit)
        target = {k: v for k, v in checked.items() if k != "value"}
        with self._lock:
            backup = self._snapshot_locked()
            entry = self.blend.get(_key(path))
            kept = tuple(item for item in (entry.edits if entry else ())
                         if {k: v for k, v in item.items() if k != "value"} != target)
            self.blend[_key(path)] = BlendDraftEntry(str(path), str(label or path), kept + (checked,))
            listeners = self._commit_locked(backup)
        self._notify_listeners(listeners)

    def remove_blend_edit(self, path: str, owner: str, member: str, index: int = 0, element: int = 0) -> bool:
        target = {"owner": str(owner), "member": str(member), "index": int(index), "element": int(element)}
        with self._lock:
            backup = self._snapshot_locked()
            entry = self.blend.get(_key(path))
            if entry is None:
                return False
            kept = tuple(item for item in entry.edits if {k: v for k, v in item.items() if k != "value"} != target)
            if len(kept) == len(entry.edits):
                return False
            if kept:
                self.blend[_key(path)] = BlendDraftEntry(entry.path, entry.label, kept)
            else:
                del self.blend[_key(path)]
            listeners = self._commit_locked(backup)
        self._notify_listeners(listeners)
        return True

    def clear_blend(self) -> None:
        listeners: list[Callable[[], None]] = []
        with self._lock:
            backup = self._snapshot_locked()
            if self.blend:
                self.blend.clear()
                listeners = self._commit_locked(backup)
        if listeners:
            self._notify_listeners(listeners)

    def clear(self) -> None:
        listeners: list[Callable[[], None]] = []
        with self._lock:
            backup = self._snapshot_locked()
            if self.speed or self.combat or self.blend:
                self.speed.clear()
                self.combat.clear()
                self.blend.clear()
                listeners = self._commit_locked(backup)
        if listeners:
            self._notify_listeners(listeners)

    def clear_speed(self) -> None:
        listeners: list[Callable[[], None]] = []
        with self._lock:
            backup = self._snapshot_locked()
            if self.speed:
                self.speed.clear()
                listeners = self._commit_locked(backup)
        if listeners:
            self._notify_listeners(listeners)

    def clear_combat(self) -> None:
        listeners: list[Callable[[], None]] = []
        with self._lock:
            backup = self._snapshot_locked()
            if self.combat:
                self.combat.clear()
                listeners = self._commit_locked(backup)
        if listeners:
            self._notify_listeners(listeners)

    @property
    def empty(self) -> bool:
        with self._lock:
            return not self.speed and not self.combat and not self.blend

    # --- persistence --------------------------------------------------------------------

    def to_data(self) -> dict[str, object]:
        return {"schema": DRAFT_SCHEMA, "saved_at": self.saved_at,
                "speed": [entry.to_data() for entry in self.speed_entries()],
                "combat": [entry.to_data() for entry in self.combat_entries()],
                "blend": [entry.to_data() for entry in self.blend_entries()]}

    def save(self) -> None:
        if self.path is None:
            return
        from cdmw.core.atomic_file import atomic_write_text

        with self._lock:
            self.saved_at = time.time()
            if self.empty:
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
        for value in data.get("combat") or ():
            try:
                combat = CombatDraftEntry.from_data(value)
            except (SpeedTuningError, TypeError, ValueError) as exc:
                problems.append(str(exc))
                continue
            draft.combat[_key(combat.path)] = combat
        for value in data.get("blend") or ():
            try:
                blend = BlendDraftEntry.from_data(value)
            except (SpeedTuningError, TypeError, ValueError) as exc:
                problems.append(str(exc))
                continue
            draft.blend[_key(blend.path)] = blend
        draft.saved_at = float(data.get("saved_at") or 0.0)
        if problems:
            draft.load_error = "Some saved speed changes could not be restored: " + "; ".join(problems[:3])
            draft.path = None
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
    "BlendDraftEntry",
    "COMBAT_EDIT_TYPES",
    "STRUCTURE_OPS",
    "check_blend_edit",
    "CombatDraftEntry",
    "DRAFT_FILE_NAME",
    "check_combat_edit",
    "MotionModDraft",
    "SpeedDraftEntry",
    "default_draft_path",
    "forget_shared_drafts",
    "motion_mod_draft",
]
