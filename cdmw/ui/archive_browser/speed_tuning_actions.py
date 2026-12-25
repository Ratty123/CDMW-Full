"""Archive Browser actions behind the speed pages (experimental): read on a worker, export.

Animation speed is shown in Motion & Combat > Moves & Animation > Set Speed; the prefab speed
values and the speed tables open in the Prefab Speeds window (`cdmw/ui/speed_prefabs/hosting.py`,
`prefab_speeds_window.py`). The Archive Browser builds the one workspace behind them (it owns the archive
reads and the workers) and still opens Animation speed from the Action Charts button's menu,
from the right-click menu of a `.paac` file and as the registry command `browse.speed_tuning`.
Building the workspace reads nothing: the sets are read when Animation speed is first shown,
and the chart index a prefab search needs is read when the first search starts. In Motion &
Combat the page's export button queues the set for Your mod (`motion_mod_draft`) instead of
writing a `0036` mod; the AI tools keep the legacy writer.
Its sets are read from the same chart index the Action Chart Editor uses, and exports go
through the action chart mod writer, so the Action Chart Editor and Crimson Live Edit can
open the mods. The Prefabs page's search and its batch (every listed prefab scaled into
one item package) run here too.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import threading
from typing import Callable, Mapping, Optional, Sequence

from PySide6.QtCore import QObject, Qt, QThread, Signal, Slot
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox
from shiboken6 import isValid

from cdmw.core.action_chart_binary import ActionChartError
from cdmw.core.archive_resident_index import ResidentArchiveSource
from cdmw.core.prefab_binary import decode_prefab_binary, walk_is_determined
from cdmw.domain.archives.prefab_speed import CATEGORIES
from cdmw.models import ArchiveEntry
from cdmw.services.action_chart_edit_service import ChartArchiveIndex, chart_archive_index, mod_destination
from cdmw.services.chart_scan_cache import cached_chart_scan
from cdmw.services.animation_speed_service import (
    SpeedCharacter,
    SpeedExportResult,
    SpeedFactors,
    SpeedModSummary,
    SpeedProfileOutcome,
    SpeedProfilePlan,
    export_speed_mod,
    export_speed_profile,
    linked_sets,
    list_characters,
    plan_speed_profile,
    plan_speed_set,
    read_speed_set,
    served_by,
    speed_mod_summary,
    speed_profile_outcome,
)
from cdmw.services.archive_read_service import read_archive_entry_data
from cdmw.services.independent_prefab_package import MAX_PREFAB_REPLACEMENTS
from cdmw.ui.archive_browser.shell_idle import run_task_when_shell_idle

COMMAND_ID = "browse.speed_tuning"
COMMAND_LABEL = "Animation Speed in Motion & Combat (Experimental)..."
PREFAB_COMMAND_ID = "browse.prefab_speeds"
PREFAB_COMMAND_LABEL = "Prefab Speeds (Experimental)..."
#: The export button's text where the set goes to Motion & Combat's Your mod.
ADD_TO_YOUR_MOD = "Add to Your mod"


_READ_CACHE_LOCK = threading.Lock()
_READ_CACHE: OrderedDict[tuple, bytes] = OrderedDict()
_READ_CACHE_BYTES = 0
_READ_CACHE_MAX_ENTRIES = 64
_READ_CACHE_MAX_BYTES = 64 * 1024 * 1024
_RETAINED_SPEED_PREFAB_THREADS: set[QThread] = set()


def _read_cache_key(entry: object) -> Optional[tuple]:
    # Prepared files need their own size and checksum checks on every read.
    if not isinstance(entry, ArchiveEntry) or entry.prepared_path is not None:
        return None
    try:
        stamp = entry.paz_file.stat()
    except OSError:
        return None
    revision = (stamp.st_ino, stamp.st_mtime_ns, stamp.st_size)
    return (entry.paz_file, revision, entry.path, entry.offset,
            entry.comp_size, entry.orig_size, entry.flags)


def _read(entry: ArchiveEntry) -> bytes:
    global _READ_CACHE_BYTES

    key = _read_cache_key(entry)
    if key is not None:
        with _READ_CACHE_LOCK:
            cached = _READ_CACHE.get(key)
            if cached is not None:
                _READ_CACHE.move_to_end(key)
                return cached

    data = read_archive_entry_data(entry)[0]
    if key is not None and len(data) <= _READ_CACHE_MAX_BYTES:
        with _READ_CACHE_LOCK:
            previous = _READ_CACHE.pop(key, None)
            if previous is not None:
                _READ_CACHE_BYTES -= len(previous)
            _READ_CACHE[key] = data
            _READ_CACHE_BYTES += len(data)
            while _READ_CACHE and (
                len(_READ_CACHE) > _READ_CACHE_MAX_ENTRIES
                or _READ_CACHE_BYTES > _READ_CACHE_MAX_BYTES
            ):
                _old_key, evicted = _READ_CACHE.popitem(last=False)
                _READ_CACHE_BYTES -= len(evicted)
    return data


class _SpeedPrefabOpenWorker(QObject):
    completed = Signal(int, str, object, bytes, object, bool)
    failed = Signal(int, str, str)
    finished = Signal()

    def __init__(
        self,
        request_id: int,
        path: str,
        entry: ArchiveEntry,
        stop_event: threading.Event,
    ) -> None:
        super().__init__()
        self.request_id = request_id
        self.path = path
        self.entry = entry
        self.stop_event = stop_event

    @Slot()
    def run(self) -> None:
        try:
            if self.stop_event.is_set():
                return
            data = _read(self.entry)
            if self.stop_event.is_set():
                return
            document = None
            determined = True
            try:
                document = decode_prefab_binary(data)
                if self.stop_event.is_set():
                    return
                determined = walk_is_determined(data)
            except Exception:  # noqa: BLE001 - let PrefabInspectorDialog surface decode error banner
                document = None
                determined = True
            if self.stop_event.is_set():
                return
            self.completed.emit(self.request_id, self.path, self.entry, data, document, determined)
        except Exception as exc:  # noqa: BLE001 - reported in inspector panel
            if not self.stop_event.is_set():
                self.failed.emit(self.request_id, self.path, str(exc))
        finally:
            self.finished.emit()


@dataclass(frozen=True, slots=True)
class PreparedSpeedTuning:
    index: ChartArchiveIndex
    characters: tuple[SpeedCharacter, ...]
    #: chart -> the charts it includes, when the scan could be read (for the AI tools).
    includes: Optional[Mapping[str, Sequence[str]]] = None


def _speed_source(browser, root: str) -> Optional[ResidentArchiveSource]:
    return ResidentArchiveSource.capture(getattr(browser, "archive_catalogue_service", None), root) if root else None


def prepare_speed_tuning(root: str, log: Callable[[str], None] = lambda _text: None, *,
                         resident_source: Optional[ResidentArchiveSource] = None,
                         stop_event: Optional[threading.Event] = None) -> PreparedSpeedTuning:
    """The chart index, the chart scan and every character's sets; seconds the first time."""

    log("Indexing the game's action charts and clips (the first time takes a few seconds)")
    index = chart_archive_index(root, resident_source=resident_source, stop_event=stop_event)
    log("Finding which charts each set includes (the first time takes a few seconds)")
    try:
        includes = dict(cached_chart_scan(index, _read, stop_event=stop_event).includes)
    except (ActionChartError, OSError, ValueError):
        includes = None
    characters = list_characters(index, _read, includes=includes)
    if not characters:
        raise ActionChartError("No character action charts were found in the game archives.")
    return PreparedSpeedTuning(index, characters, includes)


TOOL_KEY = "speed_prefabs"


class ArchiveSpeedTuningActionsMixin:
    """Build the speed pages, export its mods, and search prefabs for speed values."""

    def _with_speed_workspace(self, show: Callable[[object], None]) -> None:
        """Build the Speed workspace if needed (reads nothing) and let ``show`` route to its page's tab.

        The page's own `show_page` activates the tab that hosts it (Motion & Combat, Prefabs &
        World or Game Tables). A holder without `ensure_widget` (an older shell, a test) is
        activated by key and shown once built, as the tab was.
        """

        shell = self.shell
        container = getattr(shell, "speed_prefabs_tab", None)
        if container is None:
            return
        ensure = getattr(container, "ensure_widget", None)
        if callable(ensure):
            show(ensure())
            return
        activate = getattr(shell, "_activate_tool_key", None)
        if not callable(activate):
            return
        activate(TOOL_KEY)
        when_created = getattr(container, "when_created", None)
        if callable(when_created):
            when_created(show)  # at once when the workspace exists, else as soon as it is built
        else:
            show(container)

    def _open_speed_tuning(self, chart_path: str = "") -> None:
        """Show Motion & Combat > Moves & Animation > Set Speed, on the given chart when possible."""

        def _show(workspace) -> None:
            if workspace.load_failed:
                self._load_speed_workspace(workspace)
            if not workspace.open_set(chart_path, single=True):
                self._report_unlisted_speed_set(chart_path)

        self._with_speed_workspace(_show)

    def _report_unlisted_speed_set(self, chart_path: str) -> None:
        from cdmw.ui.speed_prefabs.workspace import unlisted_set_message

        self.shell.set_status_message(unlisted_set_message(chart_path), error=True)

    def _open_current_archive_speed_tuning(self) -> None:
        entry = self._current_archive_action_chart_entry()
        self._open_speed_tuning(entry.path if entry is not None else "")

    def create_speed_workspace(self):
        """The speed pages, on their loading page; the charts are read on a worker."""

        from cdmw.ui.archive_browser.game_table_actions import GameTableEditPanel
        from cdmw.ui.speed_prefabs.workspace import SpeedPrefabsWorkspace

        state: dict[str, object] = {}
        self._speed_state = state
        holder: dict[str, object] = {}
        self._speed_holder = holder

        def index() -> ChartArchiveIndex:
            found = state.get("index")
            if found is None:
                raise ActionChartError("The game's action charts are still being read.")
            return found  # type: ignore[return-value]

        def _linked(path: str):
            try:
                return linked_sets(index(), _read, path)
            except (ActionChartError, OSError, ValueError):
                return ()

        panel = GameTableEditPanel(side_by_side=True, bulk=True)
        panel.setObjectName("speedGameTablePanel")
        panel.editor.set_table_choice_visible(False)  # the page's own AI movement / Pushed objects buttons choose
        self._attach_game_table_panel(panel)
        from cdmw.ui.speed_prefabs.hosting import route_speed_page

        def _queued_set(path: str):
            from cdmw.services.motion_mod_draft import motion_mod_draft

            norm = str(path or "").replace("\\", "/").strip("/").lower()
            return motion_mod_draft().speed.get(norm)

        workspace = SpeedPrefabsWorkspace(
            (),
            load_set=lambda path: read_speed_set(index(), _read, path, mod_folder=holder.get("mod_folder")),
            plan=lambda path, factors, linked: plan_speed_set(index(), _read, path, factors, linked=linked),
            linked_of=_linked,
            export=lambda path, factors, linked: self._queue_speed_set(workspace, path, factors, linked),
            export_sets=lambda paths, factors: self._queue_speed_sets(workspace, paths, factors),
            open_mod=lambda summary=None: (self._choose_speed_mod(workspace, holder) if summary is None
                                           else self._use_speed_mod(workspace, holder, summary)),
            close_mod=lambda: self._close_speed_mod(workspace, holder),
            open_chart=self._open_action_chart_editor,
            prefab_search=lambda category: self._with_speed_index(
                workspace, lambda found: self._search_speed_prefabs(workspace, found, category)),
            open_prefab=lambda path: self._with_speed_index(
                workspace, lambda found: self._open_speed_prefab(workspace, found, path)),
            scale_prefabs=lambda paths, factor, category: self._with_speed_index(
                workspace, lambda found: self._scale_speed_prefabs(workspace, found, paths, factor, category)),
            prefab_categories=tuple(CATEGORIES.items()),
            open_game_table=lambda table: self._show_game_table(panel, table),
            game_table_panel=panel,
            retry_load=lambda: self._load_speed_workspace(workspace),
            on_show=lambda: self._refresh_speed_workspace(workspace),
            export_text=ADD_TO_YOUR_MOD,
            is_queued=lambda path: _queued_set(path) is not None,
            queued_set=_queued_set,
        )
        workspace.setObjectName(TOOL_KEY)
        # Active hosted pages are shown by their host tabs; keep unhosted pages attached.
        from cdmw.ui.speed_prefabs.hosting import PAGE_HOSTS

        for page in workspace.PAGES:
            if page in PAGE_HOSTS:
                workspace.detach_page(page)

        def route(page: str) -> None:
            window = getattr(self, "_prefab_speeds_window", None)
            if window is not None and isValid(window) and window.isVisible():
                window.show_page(page)
            route_speed_page(self.shell, page)

        workspace.set_page_router(route)
        self._speed_workspace = workspace
        return workspace

    def speed_workspace_page(self, page: str):
        """(workspace, page widget) for a host tab, building the workspace on first use; None if absent."""

        from cdmw.ui.speed_prefabs.hosting import speed_workspace_of

        workspace = speed_workspace_of(self.shell)
        if workspace is None:
            return None
        return workspace, workspace.page_widget(page)

    def motion_services(self):
        """What Motion & Combat needs from CDMW: the Animation speed page, shipped charts and the draft."""

        from cdmw.services.motion_mod_compose import shipped_chart_reader
        from cdmw.services.motion_mod_draft import motion_mod_draft
        from tools.placement_studio.motion_services import MotionServices

        def _capture_resident(root: str):
            return _speed_source(self, root)

        def _capture_mapping():
            raw = getattr(self, "archive_entries_by_normalized_path", None)
            return dict(raw) if isinstance(raw, dict) else {}

        def chart_reader():
            root = self._action_chart_root()
            if not root:
                raise ValueError("Set the game folder in Browse Archives first.")
            return shipped_chart_reader(root, resident_source=_capture_resident(root))

        def chart_reader_job():
            root = self._action_chart_root()
            resident_source = _capture_resident(root)

            def job():
                if not root:
                    raise ValueError("Set the game folder in Browse Archives first.")
                return shipped_chart_reader(root, resident_source=resident_source)

            return job

        def sound_cues(chart_path: str, clip: str):
            # Captured here, on the UI thread: a rescan may replace the browser's mapping.
            mapping = _capture_mapping()
            root = self._action_chart_root()
            resident_source = _capture_resident(root)

            def job() -> tuple:
                from cdmw.services.combat_sound_service import clip_sound_cues, sound_names_with_fallback

                if not root:
                    return ()
                data = shipped_chart_reader(root, resident_source=resident_source)(chart_path)
                if data is None:
                    return ()
                names = sound_names_with_fallback(root, mapping, resident_source=resident_source)
                return clip_sound_cues(data, chart_path, clip, names)

            return job

        def _captured():
            # On the UI thread: the game folder and the browser's entry mapping as they are now.
            mapping = _capture_mapping()
            root = self._action_chart_root()
            return root, mapping, _capture_resident(root)

        def read_file(path: str):
            root = self._action_chart_root()
            resident_source = _capture_resident(root)

            def job():
                if not root:
                    return None
                return shipped_chart_reader(root, resident_source=resident_source)(path)

            return job

        def clip_blend_uses(target):
            root = self._action_chart_root()
            source = _capture_resident(root)

            def job(cancelled, _progress):
                from types import SimpleNamespace
                from cdmw.services.action_chart_edit_service import chart_archive_index
                from cdmw.services.action_chart_timing import clip_blend_uses as find_uses
                from cdmw.services.archive_read_service import read_archive_entry_data

                if not root or cancelled():
                    return ()
                stop = SimpleNamespace(is_set=cancelled)
                index = chart_archive_index(root, resident_source=source, stop_event=stop)
                return find_uses(index, target, lambda entry: read_archive_entry_data(entry)[0], stop_event=stop)

            return job

        def sound_names():
            root, mapping, resident_source = _captured()

            def job():
                from cdmw.services.combat_sound_service import sound_names_with_fallback

                return sound_names_with_fallback(root, mapping, resident_source=resident_source)

            return job

        def chart_catalog():
            root = self._action_chart_root()
            resident_source = _capture_resident(root)

            def job(cancelled=None):
                from types import SimpleNamespace
                from cdmw.services.motion_worker_process import read_chart_catalog_cached_or_subprocess

                if not root:
                    return ()
                stop_event = None
                if callable(cancelled):
                    stop_event = getattr(cancelled, "__self__", None)
                    if not hasattr(stop_event, "is_set"):
                        stop_event = SimpleNamespace(is_set=cancelled)
                return read_chart_catalog_cached_or_subprocess(
                    root,
                    resident_source=resident_source,
                    stop_event=stop_event,
                )

            return job

        def audition(event_key: int):
            from cdmw.domain.workspace import workspace_paths

            root, mapping, resident_source = _captured()
            cache = Path(workspace_paths(Path(self.shell.settings_file_path).parent)["archive_cache_root"]) / "audio_audition"

            def job():
                from cdmw.services.audio_studio_service import lookup_from_browser_mapping
                from cdmw.services.combat_sound_service import (
                    audio_mapping_with_fallback,
                    audition_sound_event,
                    current_sound_names,
                    resident_entry_lookup,
                    sound_names_for_lookup,
                    sound_names_with_fallback,
                )

                if not mapping and resident_source is not None and root:
                    root_path = Path(str(root).strip())
                    if str(root_path) and root_path.is_dir():
                        try:
                            catalogue = resident_source.open(package_root=root_path)
                        except Exception:  # noqa: BLE001 - fall back to archive mapping on stale/unreadable source
                            catalogue = None
                        if catalogue is not None and hasattr(catalogue, "by_path"):
                            lookup = resident_entry_lookup(catalogue)
                            names = sound_names_for_lookup(lookup) or current_sound_names()
                            return audition_sound_event(lookup, names, event_key, cache)
                resolved = audio_mapping_with_fallback(root, mapping, resident_source=resident_source)
                return audition_sound_event(
                    lookup_from_browser_mapping(resolved),
                    sound_names_with_fallback(root, resolved, resident_source=resident_source),
                    event_key,
                    cache,
                )

            return job

        return MotionServices(speed_page=lambda: self.speed_workspace_page("animation"),
                              chart_reader=chart_reader, draft=motion_mod_draft, sound_cues=sound_cues,
                              read_file=read_file, sound_names=sound_names, chart_catalog=chart_catalog,
                              audition=audition, chart_reader_job=chart_reader_job, clip_blend_uses=clip_blend_uses)

    def _open_current_archive_chart_in_motion_combat(self) -> None:
        entry = self._current_archive_action_chart_entry()
        if entry is not None:
            self._open_chart_in_motion_combat(entry.path)

    def _open_chart_in_motion_combat(self, chart_path: str) -> None:
        """Motion & Combat > Moves & Speed > All charts, on ``chart_path``."""

        from cdmw.ui.shell.lazy_tool_tab import LazyToolTab

        shell = self.shell
        activate = getattr(shell, "_activate_tool_key", None)
        if callable(activate):
            activate("placement_studio")
        container = (getattr(shell, "_tool_widgets_by_key", None) or {}).get("placement_studio")
        if container is None:
            return

        def show(tab) -> None:
            opener = getattr(tab, "show_all_charts", None)
            if callable(opener):
                opener(chart_path)

        if isinstance(container, LazyToolTab):
            container.when_created(show)
            container.request_widget()
        else:
            show(container)

    def _queue_speed_set(self, workspace, path: str, factors: SpeedFactors, linked: Sequence[str]) -> None:
        """The export button in Moves & Speed: the set waits in Your mod with every other change."""

        from cdmw.services.animation_speed_service import chart_label
        from cdmw.services.motion_mod_draft import motion_mod_draft

        motion_mod_draft().set_speed(path, chart_label(path), factors, tuple(linked))
        if isValid(workspace) and hasattr(workspace, "refresh_queue_state"):
            workspace.refresh_queue_state()
        if factors.is_identity:
            self.shell.set_status_message(f"{chart_label(path)} is back at the game's speed and left Your mod.")
        else:
            self.shell.set_status_message(
                f"{chart_label(path)} is in Your mod in Motion & Combat; save it there with your other changes.")

    def _queue_speed_sets(self, workspace, paths: Sequence[str], factors: SpeedFactors) -> None:
        """All listed sets with one set of factors: one Your mod entry per set (no linked charts)."""

        from cdmw.services.animation_speed_service import chart_label
        from cdmw.services.motion_mod_draft import motion_mod_draft

        draft = motion_mod_draft()
        for path in paths:
            draft.set_speed(path, chart_label(path), factors, ())
        if isValid(workspace) and hasattr(workspace, "refresh_queue_state"):
            workspace.refresh_queue_state()
        self.shell.set_status_message(f"{len(paths)} set(s) are in Your mod in Motion & Combat.")

    def _with_speed_index(self, workspace, then: Callable[[ChartArchiveIndex], None]) -> None:
        """Run ``then(index)`` with the chart index, reading only the index (not the sets) when it is missing."""

        state = getattr(self, "_speed_state", None)
        if state is None:
            state = self._speed_state = {}
        root = self._action_chart_root()
        found = state.get("index")
        if found is not None and (state.get("root") or state.get("index_root")) == root:
            then(found)
            return
        if not root:
            self.shell.set_status_message("Set the game folder in Browse Archives first.", error=True)
            return

        source = _speed_source(self, root)

        def _task(log: Callable[[str], None]) -> ChartArchiveIndex:
            log("Indexing the game's files (the first time takes a few seconds)")
            return chart_archive_index(root, resident_source=source)

        def _done(result: object) -> None:
            if not isinstance(result, ChartArchiveIndex):
                self.shell.set_status_message(f"Could not index the game's files: {result!r}", error=True)
                return
            if not state.get("reading") and (state.get("index") is None or state.get("index_root") != root):
                # Only the index: the sets are still read when Animation speed is shown.
                state["index"] = result
                state["index_root"] = root
            if isValid(workspace):
                then(result)

        run_task_when_shell_idle(
            self.shell, workspace,
            status_message="Indexing the game's files...",
            task=_task,
            on_complete=_done,
            on_error=lambda message: self.shell.set_status_message(f"Could not index the game's files: {message}",
                                                                   error=True),
            show_archive_progress=True,
        )

    def _refresh_speed_workspace(self, workspace) -> None:
        """Called when the tab is shown: read again when the game folder changed or was set meanwhile."""

        state = getattr(self, "_speed_state", None)
        if state is None:
            state = self._speed_state = {}
        if state.get("reading") or not isValid(workspace):
            return
        root = self._action_chart_root()
        if root != state.get("root") or _speed_source(self, root) != state.get("source"):
            self._load_speed_workspace(workspace)

    def _load_speed_workspace(self, workspace) -> None:
        """Read the chart index and every character's sets on a worker, showing each step."""

        state = getattr(self, "_speed_state", None)
        if state is None:
            state = self._speed_state = {}
        if state.get("reading"):
            return
        root = self._action_chart_root()
        source = _speed_source(self, root)
        if state.get("index") is not None and (
            state.get("root", state.get("index_root")) != root or state.get("source") != source
        ):
            holder = getattr(self, "_speed_holder", None)
            if holder is not None:
                holder.clear()  # a previous mod and its destination belong to the old folder
            workspace.clear_sets()
        state["root"] = root
        state["source"] = source
        state.pop("index", None)
        state.pop("index_root", None)
        if not root:
            workspace.show_load_error("Set the game folder in Browse Archives first.")
            return
        state["reading"] = True
        workspace.show_loading()
        relay = _LoadingRelay(self)
        relay.message.connect(lambda text: isValid(workspace) and workspace.loading and workspace.show_loading(text))

        def _task(log: Callable[[str], None], stop=None) -> PreparedSpeedTuning:
            def _log(text: str) -> None:
                log(text)
                relay.message.emit(text)
            return prepare_speed_tuning(root, _log, resident_source=source, stop_event=stop)

        def _finish_read() -> bool:
            state["reading"] = False
            relay.deleteLater()
            if not isValid(workspace):
                return False
            # The root can change while waiting for the shell or while reading. Neither
            # the stale index nor a stale failure should replace the latest request.
            if self._action_chart_root() != root or _speed_source(self, root) != source:
                self._refresh_speed_workspace(workspace)
                return False
            return True

        def _failed(message: str) -> None:
            if _finish_read():
                workspace.show_load_error(message)

        def _done(result: object) -> None:
            if not _finish_read():
                return
            if not isinstance(result, PreparedSpeedTuning):
                self.shell.set_status_message(f"Could not read the action charts: {result!r}", error=True)
                workspace.show_load_error(str(result))
                return
            state["index"] = result.index
            wanted = workspace.pending_set
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                workspace.set_characters(result.characters)
            finally:
                QApplication.restoreOverrideCursor()
            if wanted and not workspace.has_set(wanted):
                self._report_unlisted_speed_set(wanted)
            else:
                self.shell.set_status_message("Set Speed (experimental) is ready.")

        run_task_when_shell_idle(
            self.shell, workspace,
            status_message="Preparing Set Speed (experimental)...",
            task=_task,
            on_complete=_done,
            on_error=_failed,
            on_waiting=lambda: workspace.show_loading("Waiting for the current background task to finish…"),
            show_archive_progress=True,
            task_accepts_cancel=True,
        )

    def _ask_speed_export(self, dialog, holder: dict) -> Optional["_Plan"]:
        """The export dialog and the folder choice; None when the user cancels or the name is taken."""

        from cdmw.ui.archive_browser.action_chart_export_dialog import SEND_TO_DMM, ActionChartExportDialog

        previous = holder.get("plan")
        details = ActionChartExportDialog(
            title=getattr(previous, "title", "") or "Speed Tuning",
            description="", author=getattr(previous, "author", ""), parent=dialog,
        )
        details.setWindowTitle("Export Speed Tuning Mod (Experimental)")
        details.keep_checkbox.setChecked(True)
        details.keep_checkbox.setEnabled(False)
        details.keep_checkbox.setToolTip("Sets exported under one mod name collect in one mod; "
                                         "a set at 1x everywhere leaves it.")
        if not details.exec() or not details.choice:
            return None
        parent = self._choose_action_chart_mod_parent(details.choice, dialog)
        if parent is None:
            return None
        try:
            mod_destination(parent, details.mod_title)
        except ActionChartError as exc:
            QMessageBox.warning(dialog, "Export Speed Tuning Mod (Experimental)", str(exc))
            return None
        plan = _Plan(parent, details.choice == SEND_TO_DMM, details.mod_title, details.mod_author,
                     details.mod_version, details.mod_description)
        holder["plan"] = plan
        return plan

    def _speed_export_done(self, workspace, holder: dict, plan: "_Plan", result: SpeedExportResult) -> None:
        """Say what an export wrote and mark the mod's sets in the list."""

        holder["mod_folder"] = result.folder
        if not isValid(workspace):
            return
        if result.folder is not None:
            try:
                self._show_speed_mod(workspace, speed_mod_summary(result.folder, result.charts), reload=False)
            except (ActionChartError, OSError, ValueError):
                pass  # the marks are a help; the export itself is done
        else:
            workspace.set_mod("", {}, reload=False)
        QMessageBox.information(workspace, "Speed Tuning Mod", speed_export_message(result, plan.sent))
        self.shell.set_status_message(f"Speed Tuning: wrote {result.folder or 'nothing'}")

    def _export_speed_tuning(self, dialog, index: ChartArchiveIndex, path: str, factors: SpeedFactors,
                             linked: Sequence[str], holder: dict) -> None:
        plan = self._ask_speed_export(dialog, holder)
        if plan is None:
            return
        label = PurePosixPath(path).name.removesuffix(".paac")

        def _task(log: Callable[[str], None], stop=None) -> SpeedExportResult:
            log(f"Speed Tuning (experimental): {path} ({label})")
            return export_speed_mod(index, _read, path, factors, parent=plan.parent, title=plan.title,
                                    author=plan.author, version=plan.version, description=plan.description,
                                    linked=linked, on_log=log, stop_event=stop)

        def _failed(message: str) -> None:
            self.shell.set_status_message(f"Speed Tuning export failed: {message}", error=True)
            if isValid(dialog):
                QMessageBox.warning(dialog, "Export Speed Tuning Mod (Experimental)", str(message))

        def _done(result: object) -> None:
            if not isinstance(result, SpeedExportResult):
                _failed(repr(result))
                return
            self._speed_export_done(dialog, holder, plan, result)

        run_task_when_shell_idle(
            self.shell, dialog,
            status_message=f"Writing the Speed Tuning mod {plan.title}...",
            task=_task,
            on_complete=_done,
            on_error=_failed,
            show_archive_progress=True,
            task_accepts_cancel=True,
        )

    def _export_speed_sets(self, workspace, index: ChartArchiveIndex, paths: Sequence[str], factors: SpeedFactors,
                           holder: dict) -> None:
        """One mod for every listed set: check them all on a worker, ask, then write once."""

        plan = self._ask_speed_export(workspace, holder)
        if plan is None:
            return
        paths = tuple(paths)
        title = "Export Speed Tuning Mod (Experimental)"
        relay = _ProgressRelay(self)
        relay.progress.connect(lambda done, total, text: isValid(workspace)
                               and workspace.show_batch_progress(done, total, text))

        def _ended() -> None:
            relay.deleteLater()
            if isValid(workspace):
                workspace.end_batch()

        def _failed(message: str) -> None:
            _ended()
            self.shell.set_status_message(f"Speed Tuning export failed: {message}", error=True)
            if isValid(workspace):
                QMessageBox.warning(workspace, title, str(message))

        def _check(log: Callable[[str], None], stop=None) -> "_CheckedSets":
            log(f"Speed Tuning (experimental): checking {len(paths)} listed set(s)")
            checked = plan_speed_profile(index, _read, paths, factors, stop_event=stop,
                                         on_progress=lambda done, total, path: relay.progress.emit(done, total, path))
            outcome = speed_profile_outcome(checked, parent=plan.parent, title=plan.title)
            root = getattr(index, "root", None)
            served = tuple((path, mod) for path in outcome.written if root and (mod := served_by(root, path)))
            return _CheckedSets(checked, outcome, served)

        def _write(checked: "_CheckedSets") -> None:
            def _task(log: Callable[[str], None], stop=None) -> SpeedExportResult:
                log(f"Speed Tuning (experimental): writing {len(checked.outcome.written)} set(s) into {plan.title}")
                return export_speed_profile(index, _read, paths, factors, parent=plan.parent, title=plan.title,
                                            author=plan.author, version=plan.version, description=plan.description,
                                            plan=checked.plan, on_log=log, stop_event=stop)

            def _done(result: object) -> None:
                if not isinstance(result, SpeedExportResult):
                    _failed(repr(result))
                    return
                _ended()
                self._speed_export_done(workspace, holder, plan, result)

            run_task_when_shell_idle(
                self.shell, workspace,
                status_message=f"Writing the Speed Tuning mod {plan.title}...",
                task=_task,
                on_complete=_done,
                on_error=_failed,
                show_archive_progress=True,
                task_accepts_cancel=True,
            )

        def _checked(result: object) -> None:
            if not isinstance(result, _CheckedSets):
                _failed(repr(result))
                return
            if not isValid(workspace):
                relay.deleteLater()
                return
            text, details = profile_summary(result.plan, result.outcome, result.served, plan.title)
            if not result.outcome.written and not result.outcome.removed:
                _ended()
                box = QMessageBox(QMessageBox.Icon.Information, title, text, QMessageBox.StandardButton.Ok, workspace)
                box.setDetailedText(details)
                box.exec()
                return
            box = QMessageBox(QMessageBox.Icon.Question, title, text,
                              QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, workspace)
            box.setDefaultButton(QMessageBox.StandardButton.Yes)
            box.setDetailedText(details)
            if box.exec() != QMessageBox.StandardButton.Yes:
                _ended()
                return
            _write(result)

        workspace.show_batch_progress(0, 0)
        run_task_when_shell_idle(
            self.shell, workspace,
            status_message="Checking the listed sets...",
            task=_check,
            on_complete=_checked,
            on_error=_failed,
            show_archive_progress=True,
            task_accepts_cancel=True,
        )

    # --- reopening a speed mod ------------------------------------------------------------

    def _show_speed_mod(self, workspace, summary: SpeedModSummary, *, reload: bool = True) -> None:
        workspace.set_mod(summary.title, summary.charts, folder=str(summary.folder), derived=summary.derived,
                          reload=reload)

    def _choose_speed_mod(self, workspace, holder: dict) -> None:
        """Start from > A speed mod you made: choose its folder and show its factors."""

        selected = QFileDialog.getExistingDirectory(workspace, "Choose a Speed Tuning Mod Folder",
                                                    str(self._action_chart_mods_start()))
        if selected:
            self._open_speed_mod(workspace, holder, Path(selected))

    def _open_speed_mod(self, workspace, holder: dict, folder: Path) -> None:
        """Read the mod in ``folder`` on a worker; its sets then open with the mod's factors."""

        def _task(log: Callable[[str], None]) -> SpeedModSummary:
            log(f"Reading the speed mod: {folder}")
            return speed_mod_summary(folder)

        def _failed(message: str) -> None:
            self.shell.set_status_message(f"Could not read the speed mod: {message}", error=True)
            if isValid(workspace):
                QMessageBox.warning(workspace, "Set Speed", str(message))

        def _done(result: object) -> None:
            if not isinstance(result, SpeedModSummary):
                _failed(repr(result))
                return
            self._use_speed_mod(workspace, holder, result)

        run_task_when_shell_idle(
            self.shell, workspace,
            status_message="Reading the speed mod...",
            task=_task,
            on_complete=_done,
            on_error=_failed,
            show_archive_progress=True,
        )

    def _use_speed_mod(self, workspace, holder: dict, summary: SpeedModSummary) -> None:
        """Make ``summary``'s mod the open one: its sets open with its factors, and exports update it."""

        holder["mod_folder"] = summary.folder
        # The next export is prefilled with this mod's name, so it updates the mod.
        holder["plan"] = _Plan(summary.folder.parent, False, summary.title, summary.author, summary.version, "")
        if isValid(workspace):
            self._show_speed_mod(workspace, summary)
            self.shell.set_status_message(f"Set Speed shows the mod {summary.title}.")

    def _close_speed_mod(self, workspace, holder: dict) -> None:
        holder.pop("mod_folder", None)
        holder.pop("plan", None)
        workspace.set_mod("", {})

    # --- prefabs --------------------------------------------------------------------------

    def _search_speed_prefabs(self, workspace, index: ChartArchiveIndex, category: str) -> None:
        from cdmw.services.prefab_speed_service import search_speed_prefabs

        relay = _ProgressRelay(self)
        relay.progress.connect(lambda done, total, text: isValid(workspace)
                               and workspace.show_prefab_progress(done, total, text))

        def _task(log: Callable[[str], None], stop=None):
            entries = [entry for path in index.paths_by_extension.get(".prefab", ())
                       if (entry := index.entry_for_path(path)) is not None]
            first = f"Reading the type tables of {len(entries):,} prefabs (the first search takes a few minutes)"
            log(first)
            relay.progress.emit(0, len(entries), first)

            def _progress(done: int, total: int) -> None:
                log(f"{done:,} of {total:,} prefabs read")
                relay.progress.emit(done, total, f"{done:,} of {total:,} prefabs read…")

            return search_speed_prefabs(entries, _read, category=category, key=index, on_progress=_progress,
                                        stop_event=stop)

        def _done(result: object) -> None:
            relay.deleteLater()
            if not isValid(workspace):
                return
            if not isinstance(result, tuple):
                workspace.show_prefab_results((), note=f"The search failed: {result!r}")
                return
            workspace.show_prefab_results([hit.to_data(category) for hit in result])

        def _failed(message: str) -> None:
            relay.deleteLater()
            if isValid(workspace):
                workspace.show_prefab_results((), note=f"The search failed: {message}")

        run_task_when_shell_idle(
            self.shell, workspace,
            status_message="Searching prefabs for speed values...",
            task=_task,
            on_complete=_done,
            on_error=_failed,
            on_waiting=lambda: workspace.show_prefab_progress(
                0, 0, "Waiting for the current background task to finish…"),
            show_archive_progress=True,
            task_accepts_cancel=True,
        )

    def _scale_speed_prefabs(self, workspace, index: ChartArchiveIndex, paths: Sequence[str], factor: float,
                             category: str) -> None:
        """One item package for every listed prefab: scale them on a worker, ask, then write once."""

        from cdmw.constants import PACKAGE_EXTENSION, PACKAGE_EXTENSIONS
        from cdmw.services.independent_prefab_authoring import prepare_prefab_packages, write_prefab_package
        from cdmw.services.prefab_speed_service import scale_speed_prefabs

        title = "Scale Listed Prefabs (Experimental)"
        package_root = self._action_chart_root()
        if not package_root:
            self.shell.set_status_message("Set the game package root before saving an item package.", error=True)
            return
        paths = tuple(paths)
        relay = _ProgressRelay(self)
        relay.progress.connect(lambda done, total, text: isValid(workspace)
                               and workspace.show_prefab_progress(done, total, text))

        def _ended() -> None:
            relay.deleteLater()
            if isValid(workspace):
                workspace.end_prefab_scaling()

        def _failed(message: str) -> None:
            _ended()
            self.shell.set_status_message(f"Scaling the listed prefabs failed: {message}", error=True)
            if isValid(workspace):
                QMessageBox.warning(workspace, title, str(message))

        def _scale(log: Callable[[str], None], stop=None) -> "_ScaledPrefabs":
            log(f"Prefab Speeds (experimental): scaling {len(paths)} listed prefab(s) by {factor:g}x")
            missing = tuple(path for path in paths if index.entry_for_path(path) is None)
            entries = [entry for path in paths if (entry := index.entry_for_path(path)) is not None]
            outcomes = scale_speed_prefabs(
                entries, _read, factor, category=category, stop_event=stop,
                on_progress=lambda done, total: relay.progress.emit(
                    done, total, f"{done:,} of {total:,} listed prefabs read…"))
            return _ScaledPrefabs(outcomes, missing)

        def _write(scaled: "_ScaledPrefabs", destination: Path) -> None:
            edits = {item.path: (item.source, item.patched) for item in scaled.outcomes if item.patched is not None}

            def _task(log: Callable[[str], None], stop=None) -> tuple[Path, tuple[str, ...]]:
                log(f"Checking {len(edits)} prefab(s) against the game's own copies...")
                review = prepare_prefab_packages(package_root, edits, title=destination.stem, stop_event=stop,
                                                 on_log=log)
                write_prefab_package(review, destination, stop_event=stop, on_log=log)
                return destination, review.lines

            def _done(result: object) -> None:
                if not isinstance(result, tuple) or len(result) != 2:
                    _failed(repr(result))
                    return
                _ended()
                written, lines = result
                self.shell.set_status_message(f"Wrote prefab item package: {written}")
                if isValid(workspace):
                    QMessageBox.information(workspace, title,
                                            f"Wrote prefab item package:\n{written}\n\n" + "\n".join(lines))

            run_task_when_shell_idle(
                self.shell, workspace,
                status_message="Building the prefab item package...",
                task=_task,
                on_complete=_done,
                on_error=_failed,
                show_archive_progress=True,
                task_accepts_cancel=True,
            )

        def _scaled(result: object) -> None:
            if not isinstance(result, _ScaledPrefabs):
                _failed(repr(result))
                return
            if not isValid(workspace):
                relay.deleteLater()
                return
            text, details, count = prefab_batch_summary(result.outcomes, factor, result.missing)
            if not count or count > MAX_PREFAB_REPLACEMENTS:
                _ended()
                box = QMessageBox(QMessageBox.Icon.Information, title, text, QMessageBox.StandardButton.Ok, workspace)
                box.setDetailedText(details)
                box.exec()
                return
            box = QMessageBox(QMessageBox.Icon.Question, title, text,
                              QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, workspace)
            box.setDefaultButton(QMessageBox.StandardButton.Yes)
            box.setDetailedText(details)
            if box.exec() != QMessageBox.StandardButton.Yes:
                _ended()
                return
            name = f"{category or 'prefab'}_speed_{factor:g}x".replace(".", "_")
            default = self.shell.settings_file_path.parent / "prefab_packages" / f"{name}{PACKAGE_EXTENSION}"
            selected, _filter = QFileDialog.getSaveFileName(workspace, "Save Prefab Package", str(default),
                                                            "Independent items (*.cdmw)")
            if not selected:
                _ended()
                return
            destination = Path(selected)
            if destination.suffix.lower() not in PACKAGE_EXTENSIONS:
                destination = destination.with_name(f"{destination.name}{PACKAGE_EXTENSION}")
            _write(result, destination)

        workspace.begin_prefab_scaling()
        run_task_when_shell_idle(
            self.shell, workspace,
            status_message="Scaling the listed prefabs...",
            task=_scale,
            on_complete=_scaled,
            on_error=_failed,
            show_archive_progress=True,
            task_accepts_cancel=True,
        )

    def _open_prefab_speeds(self, page: str = "prefabs", table: str = "") -> None:
        """The Prefab Speeds window: search and scale prefab speed values, or edit the speed tables."""

        def _show(workspace) -> None:
            from cdmw.ui.speed_prefabs.prefab_speeds_window import PrefabSpeedsWindow

            window = getattr(self, "_prefab_speeds_window", None)
            if window is None or not isValid(window):
                window = self._prefab_speeds_window = PrefabSpeedsWindow(workspace, self)
            if table:
                workspace.open_table(table)  # first, so the page's first visit reads no other table
            window.open(page)

        self._with_speed_workspace(_show)

    def _open_speed_game_table(self, table: str) -> None:
        """The Prefab Speeds window's Speed Tables page on ``table``."""

        self._open_prefab_speeds("tables", table)

    def _open_speed_prefab(self, workspace, index: ChartArchiveIndex, path: str) -> None:
        """Show ``path`` in the Prefab Inspector beside the search results, speed values first."""

        from cdmw.ui.archive_browser.prefab_inspector_dialog import PrefabInspectorDialog
        from cdmw.workers.thread_lifetime import release_worker_after_thread

        entry = index.entry_for_path(path)
        prev_stop = getattr(workspace, "_speed_prefab_stop_event", None)
        if prev_stop is not None:
            prev_stop.set()
        request_id = int(getattr(workspace, "_speed_prefab_request_id", 0)) + 1
        workspace._speed_prefab_request_id = request_id
        if entry is None:
            workspace._speed_prefab_stop_event = None
            workspace._speed_prefab_thread = None
            workspace.show_prefab_inspector(path, None, note=f"{path} is not in the game archives.")
            return

        stop_event = threading.Event()
        workspace._speed_prefab_stop_event = stop_event
        if not getattr(workspace, "_speed_prefab_destroy_hooked", False):
            workspace._speed_prefab_destroy_hooked = True

            def _cancel_on_destroy(_obj=None, ws=workspace) -> None:
                ws._speed_prefab_request_id = int(getattr(ws, "_speed_prefab_request_id", 0)) + 1
                active_stop = getattr(ws, "_speed_prefab_stop_event", None)
                if active_stop is not None:
                    active_stop.set()

            workspace.destroyed.connect(_cancel_on_destroy)

        workspace.show_prefab_inspector(path, None, note=f"Opening {entry.basename}...")

        def _on_completed(
            rid: int,
            req_path: str,
            req_entry: ArchiveEntry,
            data: bytes,
            document: object | None,
            determined: bool,
        ) -> None:
            if not isValid(workspace) or rid != getattr(workspace, "_speed_prefab_request_id", -1):
                return

            def _save(patched: bytes, summary: str) -> bool:
                return patched == data or self._offer_prefab_export(req_entry, data, patched, summary) is not False

            users = getattr(self, "_prefab_users_finder", None)
            inspector = PrefabInspectorDialog(
                data,
                title=f"Prefab Inspector - {req_entry.basename}",
                parent=workspace,
                on_save=_save,
                find_users=users(req_entry) if callable(users) else None,
                speed_filter=True,
                embedded=True,
                document=document,
                determined=determined,
            )
            inspector.setObjectName("speedPrefabInspector")
            inspector.title_label.setToolTip(req_path)
            workspace.show_prefab_inspector(req_path, inspector)

        def _on_failed(rid: int, req_path: str, error_text: str) -> None:
            if not isValid(workspace) or rid != getattr(workspace, "_speed_prefab_request_id", -1):
                return
            workspace.show_prefab_inspector(req_path, None, note=f"Could not read {req_path}: {error_text}")

        thread = QThread()
        worker = _SpeedPrefabOpenWorker(request_id, path, entry, stop_event)
        worker.moveToThread(thread)
        _RETAINED_SPEED_PREFAB_THREADS.add(thread)
        thread.started.connect(worker.run)
        worker.completed.connect(_on_completed, Qt.ConnectionType.QueuedConnection)
        worker.failed.connect(_on_failed, Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(thread.quit, Qt.ConnectionType.QueuedConnection)
        release_worker_after_thread(thread, worker)
        thread.finished.connect(thread.deleteLater)

        def _cleanup_thread(rid: int = request_id, t: QThread = thread) -> None:
            _RETAINED_SPEED_PREFAB_THREADS.discard(t)
            if isValid(workspace) and getattr(workspace, "_speed_prefab_thread", None) is t:
                workspace._speed_prefab_thread = None

        thread.finished.connect(_cleanup_thread, Qt.ConnectionType.QueuedConnection)
        workspace._speed_prefab_thread = thread
        workspace._speed_prefab_worker = worker
        thread.start()


class _LoadingRelay(QObject):
    """Carries the worker's progress lines to the loading page on the UI thread."""

    message = Signal(str)


class _ProgressRelay(QObject):
    """Carries the prefab search's progress (done, total, line) to the Prefabs page."""

    progress = Signal(int, int, str)


@dataclass(frozen=True, slots=True)
class _Plan:
    parent: Path
    sent: bool
    title: str
    author: str
    version: str
    description: str


@dataclass(frozen=True, slots=True)
class _CheckedSets:
    """The listed sets checked against one set of factors and against the mod they go into."""

    plan: SpeedProfilePlan
    outcome: SpeedProfileOutcome
    served: tuple[tuple[str, str], ...]  # (chart, the mounted DMM mod that already serves it)


@dataclass(frozen=True)
class _ScaledPrefabs:
    """What the scaling worker hands back: an outcome per prefab, and listed paths the archives lack."""

    outcomes: tuple
    missing: tuple[str, ...] = ()


def _range(pair: Optional[tuple[float, float]]) -> str:
    if not pair:
        return ""
    low, high = pair
    return f"{low:g}" if low == high else f"{low:g} to {high:g}"


def prefab_batch_summary(outcomes: Sequence, factor: float, missing: Sequence[str] = ()) -> tuple[str, str, int]:
    """The question asked before the listed prefabs become one package, the list behind Show
    Details, and how many prefabs would be written."""

    from cdmw.services.prefab_speed_service import NO_VALUE, NOT_READ, PARTLY_READ, UNCHANGED, UNDECIDED, ZERO_VALUES

    changed = [item for item in outcomes if item.patched is not None]
    left: dict[str, int] = {}
    for item in outcomes:
        if item.patched is None:
            # One line per kind of reason; a reason of its own (a value too large) is in the details.
            reason = next((known for known in (NOT_READ, PARTLY_READ, UNDECIDED, NO_VALUE, ZERO_VALUES, UNCHANGED)
                           if item.reason.startswith(known)), "could not be scaled")
            left[reason] = left.get(reason, 0) + 1
    if missing:
        left["not in the game archives"] = len(missing)
    values = sum(item.values for item in changed)
    lines = []
    if len(changed) > MAX_PREFAB_REPLACEMENTS:
        lines.append(f"A package holds at most {MAX_PREFAB_REPLACEMENTS} prefabs, and {len(changed)} would change. "
                     "Choose a category or search again.")
    elif changed:
        lines.append(f"Scale {values:,} value(s) in {len(changed):,} prefab(s) by {factor:g}x "
                     "and save them as one item package?")
    else:
        lines.append("None of the listed prefabs holds a speed value that can be scaled.")
    if left:
        lines.append("Left out: " + ", ".join(f"{reason} ({count:,})" for reason, count in left.items()) + ".")
    if changed:
        lines.append("")
        lines.append("Prefab speed edits have not been tested in game.")
    details = [f"{item.path}: {item.values} value(s), {_range(item.before)} -> {_range(item.after)}"
               for item in changed]
    details += [f"{item.path}: left out, {item.reason}" for item in outcomes if item.patched is None]
    details += [f"{path}: left out, not in the game archives" for path in missing]
    return "\n".join(lines), "\n".join(details), len(changed)


def profile_summary(plan: SpeedProfilePlan, outcome: SpeedProfileOutcome, served: Sequence[tuple[str, str]],
                    title: str) -> tuple[str, str]:
    """The question asked before a many-set export, and the per-chart list behind Show Details."""

    plans = {item.path.lower(): item for item in plan.plans}
    written = [plans[path.lower()] for path in outcome.written if path.lower() in plans]
    values = sum(item.changed_values for item in written)
    lines = []
    if written:
        lines.append(f"{len(written)} set(s) change ({values:,} speed values).")
    else:
        lines.append("These factors change no speed value in the listed sets.")
    if plan.unchanged:
        lines.append(f"No change in {len(plan.unchanged)} set(s).")
    if outcome.left_out:
        lines.append(f"Left out: {len(outcome.left_out)}.")
    if served:
        lines.append(f"Already served by another mounted DMM mod: {len(served)}.")
    if outcome.removed:
        lines.append(f"Taken out of the mod because these factors change nothing there: {len(outcome.removed)}.")
    if written or outcome.removed:
        lines.append("")
        lines.append(f"Write the mod {title}?")
    details = []
    for item in written:
        kinds = ", ".join(f"{kind.label} {kind.values}" for kind in item.kinds)
        details.append(f"{item.path}: {item.changed_values} value(s)" + (f" ({kinds})" if kinds else ""))
    details += [f"{path}: no change" for path in plan.unchanged]
    details += [f"{path}: left out. {reason}" for path, reason in outcome.left_out]
    details += [f"{path}: also served by the mounted DMM mod {mod}" for path, mod in served]
    details += [f"{path}: taken out of the mod" for path in outcome.removed]
    return "\n".join(lines), "\n".join(details)


def speed_export_message(result: SpeedExportResult, sent: bool) -> str:
    left_out = [f"  {path}: {reason}" for path, reason in result.left_out]
    if result.folder is None:
        if not left_out:
            return (f"Every set in {result.title} is back at the game's speed, so the mod was removed."
                    if result.removed else "Nothing was written: these factors change nothing.")
        lines = []
        if result.removed:
            lines.append(f"Every set in {result.title} is back at the game's speed, so the mod was removed.")
        else:
            lines.append("Nothing was written: these factors change nothing.")
        lines.append("")
        lines.append("Left out:\n" + "\n".join(left_out))
        return "\n".join(lines)
    where = "Sent the Speed Tuning mod to DMM" if sent else "Wrote the Speed Tuning DMM mod"
    lines = [f"{where}:\n{result.folder}", ""]
    if result.removed:
        lines.append("Back at the game's speed, so taken out of the mod: " + ", ".join(result.removed))
    if result.kept:
        lines.append("Kept as its own set, with its own factors: " + ", ".join(result.kept))
    if left_out:
        lines.append("Left out:\n" + "\n".join(left_out))
    lines.append("Charts in this mod:\n" + "\n".join(f"  {path}" for path in result.charts))
    lines.append("")
    lines.append("In DMM, enable it and click Mount. Speed Tuning is experimental: check the moves in game.")
    return "\n".join(lines)


def install_speed_tuning_command(browser):
    """Register browse.speed_tuning so the palette, app.run_command and AI tools reach it."""

    from cdmw.mcp.names import READ
    from cdmw.ui.commands.registry import Command, command_registry

    registry = command_registry()
    if registry is None:
        return None

    def reason() -> str:
        return "" if browser._action_chart_root() else "Set the game folder in Browse Archives first."

    registry.register(Command(COMMAND_ID, COMMAND_LABEL, "browse", lambda: browser._open_current_archive_speed_tuning(), reason,
                              keywords=("speed", "animation speed", "attack speed", "action chart"), effect=READ),
                      replace=True)
    registry.register(Command(PREFAB_COMMAND_ID, PREFAB_COMMAND_LABEL, "browse", lambda: browser._open_prefab_speeds(), reason,
                              keywords=("speed", "prefab", "projectile", "scale", "AI movement", "pushed objects"), effect=READ),
                      replace=True)
    return registry


__all__ = [
    "COMMAND_ID",
    "COMMAND_LABEL",
    "ArchiveSpeedTuningActionsMixin",
    "TOOL_KEY",
    "PreparedSpeedTuning",
    "install_speed_tuning_command",
    "prefab_batch_summary",
    "prepare_speed_tuning",
    "profile_summary",
    "speed_export_message",
]
