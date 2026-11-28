"""Keep a Mesh Editor document's 3D PBR Paint layers in its draft.

The helper saves a part's layers in its session folder after each change settles and
says so (``pbr_paint_edit_saved``). Then, on a worker, the layers are copied into the
document's draft (``mesh_pbr_paint_edit.keep_session_edit``) and the baked mesh maps
into the draft's local cache. Until the draft exists the layers are only in the editor
session, and the Texture Editor panel says so; a Finish creates the draft and keeps them.
Reopening the draft gives the next session its kept layers and cache before painting
starts (``seed``): starting 3D PBR Paint on the part shows them again.
"""

from __future__ import annotations

import shutil
import tempfile
import threading
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Signal

KEPT_TEXT = "3D PBR Paint layers are kept in this draft."
NOT_KEPT_TEXT = "3D PBR Paint layers are not kept yet: Finish keeps them in the draft."
RESTORED_TEXT = "3D PBR Paint layers kept in this draft are back: start 3D PBR Paint on the part to see them."
#: After a Finish the draft folder is written by the session's own save, shortly after.
WAIT_FOR_DRAFT_TRIES = 20


class _Signals(QObject):
    kept = Signal(int, object, object)  # generation, removed_keys, PbrPaintKeepResult or Exception
    seeded = Signal(int, object)


class _Job(QRunnable):
    def __init__(self, work: Callable[[], None]) -> None:
        super().__init__()
        self._work = work

    def run(self) -> None:
        self._work()


class PbrPaintEditKeeper(QObject):
    """Copies one document's kept 3D PBR Paint layers between its session and draft."""

    status = Signal(str, bool)
    kept_changed = Signal(str)

    def __init__(self, session_root: Callable[[], Path | None], draft_root: Callable[[], Path | None],
                 parent: QObject | None = None, *, pool: QThreadPool | None = None) -> None:
        super().__init__(parent)
        self._session_root = session_root
        self._draft_root = draft_root
        self._pool = pool or QThreadPool.globalInstance()
        self._signals = _Signals()
        self._signals.kept.connect(self._on_kept)
        self._signals.seeded.connect(self._on_seeded)
        self._generation = 0
        self._unkept = False
        self._saving = False
        self._again = False
        self._wait_tries = 0
        self._text = ""
        self._staged_session_root: Path | None = None
        self._staged_lock = threading.Lock()
        self._staged_refcounts: dict[Path, int] = {}
        self._staged_retired: set[Path] = set()
        #: Parts the editor discarded (Reset Paint), to remove from the draft too.
        self._removed: set[str] = set()
        #: What the last save to the draft reported, for the AI inspection tools.
        self.last_result: object = None

    def _acquire_staged_root(self, session: Path) -> Path | None:
        with self._staged_lock:
            staged = self._staged_session_root
            if staged is None or session != staged:
                return None
            self._staged_refcounts[staged] = self._staged_refcounts.get(staged, 0) + 1
            return staged

    def _release_staged_root(self, staged: Path | None) -> None:
        if staged is None:
            return
        should_remove = False
        with self._staged_lock:
            remaining = self._staged_refcounts.get(staged, 0) - 1
            if remaining > 0:
                self._staged_refcounts[staged] = remaining
            else:
                self._staged_refcounts.pop(staged, None)
                if staged in self._staged_retired:
                    self._staged_retired.discard(staged)
                    should_remove = True
        if should_remove:
            shutil.rmtree(staged, ignore_errors=True)

    def _cleanup_staged_root(self) -> None:
        with self._staged_lock:
            staged = self._staged_session_root
            self._staged_session_root = None
            if staged is None:
                return
            if self._staged_refcounts.get(staged, 0) > 0:
                self._staged_retired.add(staged)
                return
        shutil.rmtree(staged, ignore_errors=True)

    def stage_session_edit_before_dispose(self, session_root: Path | None) -> None:
        """Preserve unkept 3D PBR Paint files before ``session_root`` is disposed."""
        if not self._unkept or session_root is None:
            return
        from cdmw.services.mesh_pbr_paint_edit import CACHE_DIRNAME, EDIT_DIRNAME

        src = Path(session_root)
        if not (src / EDIT_DIRNAME).is_dir() and not (src / CACHE_DIRNAME).is_dir():
            return
        self._cleanup_staged_root()
        stage = Path(tempfile.mkdtemp(prefix="cdmw-pbr-stage-"))
        try:
            for name in (EDIT_DIRNAME, CACHE_DIRNAME):
                folder = src / name
                if folder.is_dir():
                    shutil.copytree(folder, stage / name, dirs_exist_ok=True)
        except OSError:
            shutil.rmtree(stage, ignore_errors=True)
            return
        with self._staged_lock:
            self._staged_session_root = stage

    # ----- state ------------------------------------------------------------
    def unkept(self) -> bool:
        """Whether the editor saved layers the draft does not keep yet."""

        return self._unkept

    def kept_text(self) -> str:
        return self._text

    def _show_kept_text(self, text: str) -> None:
        self._text = text
        self.kept_changed.emit(text)

    def forget(self) -> None:
        """A new session starts: nothing pending is kept for the last one."""

        self._generation += 1
        self._unkept = False
        self._removed.clear()
        self._again = False
        self._wait_tries = 0
        self.last_result = None
        self._cleanup_staged_root()
        self._show_kept_text("")

    # ----- saving -----------------------------------------------------------
    def saved(self) -> None:
        """The helper saved layers in its session folder: keep them in the draft."""

        self._unkept = True
        self.save_now()

    def removed(self, key: str) -> None:
        """The editor discarded a part's layers (Reset Paint): the draft forgets them too."""

        if key:
            self._removed.add(str(key))
        self._unkept = True
        self.save_now()

    def finished(self) -> None:
        """A Finish was accepted: keep the layers as soon as the draft folder exists."""

        if not self._unkept:
            return
        self._wait_tries = WAIT_FOR_DRAFT_TRIES
        self.save_now()

    def save_now(self) -> None:
        if not self._unkept:
            return
        session, draft = self._roots()
        if session is None:
            return
        if draft is None:
            if self._wait_tries > 0:
                self._wait_tries -= 1
                QTimer.singleShot(500, self, self.save_now)
            self._show_kept_text(NOT_KEPT_TEXT)
            return
        if self._saving:
            self._again = True
            return
        self._saving = True
        generation, signals = self._generation, self._signals
        removed, self._removed = set(self._removed), set()
        staged_lease = self._acquire_staged_root(session)

        def work() -> None:
            from cdmw.services.mesh_pbr_paint_edit import keep_session_edit, remove_kept_parts

            result: object = None
            try:
                if generation == self._generation:
                    remove_kept_parts(draft, removed)
                    result = keep_session_edit(session, draft)
            except Exception as exc:  # noqa: BLE001
                result = exc
            finally:
                self._release_staged_root(staged_lease)
                try:
                    signals.kept.emit(generation, removed, result)
                except RuntimeError:
                    pass

        self._pool.start(_Job(work))

    def _on_kept(self, generation: int, removed: object, result: object) -> None:
        self._saving = False
        if generation == self._generation:
            if isinstance(result, Exception):
                if isinstance(removed, (set, list, tuple)):
                    self._removed.update(str(item) for item in removed if item)
                self.status.emit(f"The 3D PBR Paint layers could not be kept in the draft: {result}", True)
            else:
                self.last_result = result
                for problem in getattr(result, "problems", ()):
                    self.status.emit(f"A 3D PBR Paint part was not kept: {problem}", True)
                if not getattr(result, "problems", ()):
                    self._unkept = False
                    # Nothing left to keep (every part was reset): say nothing.
                    self._show_kept_text(KEPT_TEXT if getattr(result, "parts", 0) else "")
                    if not self._again:
                        self._cleanup_staged_root()
        if self._again:
            self._again = False
            self._unkept = True
            self.save_now()

    # ----- reopening --------------------------------------------------------
    def seed(self) -> bool:
        """The editor of a reopened draft is ready: give it the draft's kept layers."""

        session, draft = self._roots()
        if session is None or draft is None:
            return False
        from cdmw.services.mesh_pbr_paint_edit import EDIT_DIRNAME, LOCAL_DIRNAME

        if not (draft / EDIT_DIRNAME).is_dir() and not (draft / LOCAL_DIRNAME).is_dir():
            return False
        generation, signals = self._generation, self._signals

        def work() -> None:
            from cdmw.services.mesh_pbr_paint_edit import seed_session_edit

            try:
                result: object = seed_session_edit(draft, session)
            except (OSError, ValueError) as exc:
                result = exc
            try:
                signals.seeded.emit(generation, result)
            except RuntimeError:
                pass

        self._pool.start(_Job(work))
        return True

    def _on_seeded(self, generation: int, result: object) -> None:
        if generation != self._generation:
            return
        if isinstance(result, Exception):
            self.status.emit(f"The 3D PBR Paint layers kept in this draft could not be read: {result}", True)
            return
        for problem in getattr(result, "problems", ()):
            self.status.emit(f"A kept 3D PBR Paint part could not be read: {problem}", True)
        if getattr(result, "parts", 0):
            self._show_kept_text(RESTORED_TEXT)

    def _roots(self) -> tuple[Path | None, Path | None]:
        session = self._session_root()
        try:
            session_path = Path(session) if session is not None and Path(session).is_dir() else None
        except (OSError, TypeError, ValueError):
            session_path = None
        if session_path is None and self._staged_session_root is not None and self._staged_session_root.is_dir():
            session_path = self._staged_session_root
        return session_path, self._draft_root()


__all__ = ["KEPT_TEXT", "NOT_KEPT_TEXT", "PbrPaintEditKeeper", "RESTORED_TEXT"]
