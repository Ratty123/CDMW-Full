"""The clip browser: find any of the install's motion clips and play it on the rig.

Enumerating the archive tables takes a few seconds, which is far too long to spend in one
call, so indexing advances a slice per event-loop turn and the browser stays usable — showing
the pinned baseline — while it completes. The list is capped and reports what it is hiding,
because a silently truncated result reads as "that clip is not in the game".
"""

from __future__ import annotations

from .glossary import MATCH_LABEL
from .clip_names import rig_label, trimmed
from .layout_util import fit_popup

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QVBoxLayout,
    QWidget,
)

from .clips import ALL_CATEGORIES, ANY, ClipIndex, read_clip
from .playback import coverage, load_clip

#: Rows past this are not worth painting; the filter is the way to find a clip, not scrolling.
_LIST_LIMIT = 800

_INDEXING_MESSAGE = "Indexing animations; the latest selection will open when ready"


class ClipBrowserMixin:
    """Clip search and load. Mixed into `PlacementStudioWindow`."""

    def _init_clip_state(self) -> None:
        """The index, and the controls it reports to, before the Animations tab is built.

        Carry starts the index too (to offer draws for a new spot), so its status, progress
        and the carry filter exist from the start; the list itself waits for the tab.
        """

        self._clip_index = ClipIndex()
        self._clip_scan = None
        self._clip_scan_timer = None
        self._clip_index_task = None
        self._clip_index_started = False
        #: A list refresh asked for while the tab was not built, and the index note that
        #: stood in the status line after it; both are honoured when the tab is built.
        self._clip_list_stale = False
        self._clip_note_pending = ""

        # Shown once a carry position has been picked: the whole point of measuring which
        # draws start where is being able to see only those.
        self._clip_carry_box = QCheckBox("Only draws for this spot")
        self._clip_carry_box.setToolTip(
            "Show only the take-out and put-away animations that start from where the "
            "selected item is currently carried.\n\n"
            f"Needs {MATCH_LABEL} (Animations > Replace draws) to have been run once."
        )
        self._clip_carry_box.toggled.connect(self._refresh_clip_list)
        self._carry_filter_zone = ""

        self._clip_status = QLabel("Indexing the archives…")
        self._clip_status.setObjectName("HintLabel")
        # Progress rather than a spinner: the walk knows how many packages it will visit, and
        # "half way" is the difference between waiting and wondering whether it has hung.
        self._clip_progress = QProgressBar()
        self._clip_progress.setMaximumWidth(140)
        self._clip_progress.setTextVisible(False)
        self._clip_progress.setRange(0, 0)  # busy until the package total is known

    def _build_clip_browser(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        self._clip_rig_box = QComboBox()
        self._clip_rig_box.setMinimumWidth(110)
        self._clip_rig_box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self._clip_rig_box.addItem(ANY, ANY)
        self._clip_rig_box.currentIndexChanged.connect(self._refresh_clip_list)
        self._clip_category_box = QComboBox()
        for label in ALL_CATEGORIES:
            self._clip_category_box.addItem(label, label)
        self._clip_category_box.currentIndexChanged.connect(self._refresh_clip_list)

        self._clip_lod_box = QCheckBox("Distant versions")
        self._clip_lod_box.setToolTip(
            "Also list the simplified copies the game uses when the character is far away. "
            "Same motion, less detail."
        )
        self._clip_lod_box.toggled.connect(self._refresh_clip_list)
        self._clip_facets = {}
        for key, label in (("facial", "Facial"), ("additive", "Additive"),
                           ("equipment", "Equipment"), ("story", "NPC / story")):
            box = QCheckBox(label)
            box.setToolTip(f"Include {label.lower()} animation clips")
            box.toggled.connect(self._refresh_clip_list)
            self._clip_facets[key] = box

        self._clip_search = QLineEdit()
        self._clip_search.setPlaceholderText("Search, e.g. sword weapon_out")
        self._clip_search.setToolTip("Every word must appear in the animation's name.")
        self._clip_search.setClearButtonEnabled(True)
        self._clip_search.textChanged.connect(self._refresh_clip_list)
        layout.addWidget(self._clip_search)

        from . import ui_kit as kit

        filters = kit.checkbox_menu(
            "Filters", (self._clip_carry_box, self._clip_lod_box, *self._clip_facets.values()),
            "Which animations the list includes.")
        layout.addWidget(kit.row(kit.caption("Rig"), self._clip_rig_box, kit.caption("Kind"),
                                 self._clip_category_box, None, filters, stretch=False))

        self._clip_list = QListWidget()
        self._clip_list.setSelectionMode(QAbstractItemView.SingleSelection)
        self._clip_list.setUniformItemSizes(True)
        self._clip_list.itemDoubleClicked.connect(lambda _item: self._load_selected_clip())
        self._clip_list.currentItemChanged.connect(self._on_clip_selection)
        layout.addWidget(self._clip_list, 1)

        footer = QHBoxLayout()
        footer.addWidget(self._clip_status, 1)
        footer.addWidget(self._clip_progress)
        self._clip_load_button = kit.primary("Play", "Play this animation on the character. "
                                                     "You can also double-click a row.")
        self._clip_load_button.setEnabled(False)
        self._clip_load_button.clicked.connect(self._load_selected_clip)
        footer.addWidget(self._clip_load_button)
        layout.addLayout(footer)

        return panel

    # ── indexing ────────────────────────────────────────────────────

    def _init_clip_tab(self) -> None:
        """Index when the tab is first opened, not while the studio is still coming up.

        Built at startup, this scan ran on the UI thread alongside the viewport's first
        frames and the archive content read, and the viewport dropped frames for the whole
        five seconds it took — which is what "low FPS at the start, fine afterwards" was.
        Nothing outside this tab draws clips, so nothing outside it has to wait for them.
        """

        self._lower.currentChanged.connect(self._on_tab_changed_for_clips)

    def _on_tab_changed_for_clips(self, index: int) -> None:
        # Matched by page rather than by tab number: a number has to be re-checked every
        # time a tab is inserted.
        from .layout_util import is_current_page

        if is_current_page(self._built_attr("_animation_page")):
            self._ensure_clip_index()

    def _ensure_clip_index(self, *, wait: bool = False) -> None:
        """Start bounded preparation; consumers normally use `_when_clips_ready`."""

        if not self._clip_index_started:
            self._clip_index_started = True
            self._start_clip_index()
        if wait:
            self._drain_clip_index()

    def _drain_clip_index(self) -> None:
        """Compatibility for synchronous consumers; Qt stays alive while the worker runs."""
        from PySide6.QtCore import QEventLoop
        task = getattr(self, '_clip_index_task', None)
        if self._clip_scan is not None and task is not None and task.busy:
            loop = QEventLoop()
            self._clip_wait_loop = loop
            task.idle.connect(loop.quit)
            try:
                loop.exec()
            finally:
                task.idle.disconnect(loop.quit)
                self._clip_wait_loop = None

    @property
    def clip_index_ready(self) -> bool:
        """Whether the index has finished. Callers use it to say so rather than show nothing."""

        return self._clip_index_started and self._clip_scan is None

    def _start_clip_index(self) -> None:
        from .background import LatestTask
        from .corpus import game_root, baseline_root
        from .loading import prepare_clip_index
        root, baseline = game_root(), baseline_root()
        task = getattr(self, '_clip_index_task', None)
        if task is None:
            task = self._clip_index_task = LatestTask(self)
            task.setObjectName('clip_index_preparation')
            task.ready.connect(self._clip_index_prepared)
            task.progress.connect(self._clip_index_progress)
        # Existing replacement-workspace consumers use None to mean finished.
        self._clip_scan = True
        source = getattr(self, "_resident_source", None)
        task.submit(lambda cancelled, progress: prepare_clip_index(
            root, baseline, cancelled, progress, **({"resident_source": source} if source is not None else {})))

    def _clip_index_progress(self, done, total):
        bar = getattr(self, "_clip_progress", None)
        if bar is not None and total > 0:
            bar.setRange(0, total)
            bar.setValue(done)

    def _clip_index_prepared(self, result, error):
        if result is None:
            self._stop_clip_index()
            self._clip_status.setText(error)
            self._deliver_clip_requests()
            return
        index, note = result
        self._on_clip_index_ready(index)
        if note:
            self._clip_status.setText(note)
            self._clip_note_pending = note

    def _on_clip_index_ready(self, index) -> None:
        """Publish a complete prepared index on the owning UI thread."""

        self._stop_clip_index()
        self._clip_index_started = True
        self._clip_index = index
        self._populate_clip_rigs()
        self._refresh_clip_list()
        if self._tab_built("edit"):
            self._refresh_clip_edit_picker()

        self._deliver_clip_requests()

    def _when_clips_ready(self, key, action):
        """Queue the latest immutable request per consumer without draining the index."""
        self._ensure_clip_index()
        if self.clip_index_ready:
            action()
            return
        pending = getattr(self, '_clip_ready_requests', None)
        if pending is None:
            pending = self._clip_ready_requests = {}
        pending[key] = (self._session, action)
        self.statusBar().showMessage(_INDEXING_MESSAGE)

    def _deliver_clip_requests(self):
        requests = getattr(self, '_clip_ready_requests', {})
        self._clip_ready_requests = {}
        # The wait is over, whichever way it ended. Whatever a request says next replaces this.
        bar = self.statusBar()
        if bar is not None and bar.currentMessage() == _INDEXING_MESSAGE:
            bar.clearMessage()
        current_model = getattr(self._session, "model", None) if self._session is not None else None
        for session, action in requests.values():
            if session is self._session or (
                session is not None
                and self._session is not None
                and getattr(session, "model", None) == current_model
            ):
                action()

    def _populate_clip_rigs(self) -> None:
        """Default to the rig this session actually loaded — that is what will play."""

        if not self._tab_built("animations"):
            return  # `_animations_tab_built` fills it
        session_rig = ""
        if self._session is not None:
            for rig in self._clip_index.rigs():
                if rig.endswith("/" + self._session.model):
                    session_rig = rig
                    break
        self._clip_rig_box.blockSignals(True)
        self._clip_rig_box.clear()
        self._clip_rig_box.addItem(ANY, ANY)
        for rig in self._clip_index.rigs():
            # The code first, then whatever the install actually says about it. Nothing names
            # the other rigs, so they stay codes rather than being guessed at.
            self._clip_rig_box.addItem(rig_label(rig), rig)
        # The closed control stays narrow so it does not widen the row, but the popup must not:
        # elided down the middle, `10_pgw (playable)` came out as `10_pgw...yable)`, unreadable
        # at both ends and identical to its neighbours.
        fit_popup(self._clip_rig_box)
        if session_rig:
            position = self._clip_rig_box.findData(session_rig)
            if position >= 0:
                self._clip_rig_box.setCurrentIndex(position)
        self._clip_rig_box.blockSignals(False)

    # ── list ────────────────────────────────────────────────────────

    def _refresh_clip_list(self) -> None:
        from .clips import summarise

        if not self._tab_built("animations"):
            # Done when the tab is built. A later refresh replaces whatever note stood in
            # the status line, as it would have done on a built list.
            self._clip_list_stale = True
            self._clip_note_pending = ""
            return
        self._clip_list_stale = False
        self._clip_note_pending = ""
        # The carry filter is applied after the index's own filter, and before the limit, so
        # "8 draws from the back" is never truncated away by 800 unrelated locomotion clips.
        wanted = self._carry_zone_filter()
        found, total = self._clip_index.filter(
            rig=self._clip_rig_box.currentData() or ANY,
            category=self._clip_category_box.currentData() or ANY,
            text=self._clip_search.text(),
            include_lod=self._clip_lod_box.isChecked(),
            **{f"include_{key}": box.isChecked() for key, box in self._clip_facets.items()},
            limit=None if wanted else _LIST_LIMIT,
        )
        if wanted is not None:
            rank = self._carry_clip_ranking()
            found = [entry for entry in found if entry.name in wanted]
            # Draws first and strongest reach first, so the top of the list is the clip the
            # new carry position actually calls for rather than whatever sorts first by name.
            found.sort(key=lambda entry: rank.get(entry.name, len(rank)))
            found = found[:_LIST_LIMIT]
            total = len(found)
        self._clip_list.setUpdatesEnabled(False)
        self._clip_list.clear()
        for entry in found:
            # The trimmed name, with the file name a hover away. A row of
            # `cd_boarmimic_basic_00_00_nor_move_walkfast_turn180l_stt_00` is mostly parts that
            # are the same on every row; what is left after taking those out still names the
            # file on disk, which a translation into prose would not.
            item = QListWidgetItem(f"{trimmed(entry.name)}    [{entry.category}]")
            item.setData(Qt.UserRole, entry)
            item.setToolTip(f"{entry.name}\n{entry.path}")
            self._clip_list.addItem(item)
        self._clip_list.setUpdatesEnabled(True)
        self._clip_status.setText(summarise(found, total, _LIST_LIMIT))
        self._clip_load_button.setEnabled(self._clip_list.currentItem() is not None)

    def _on_clip_selection(self, current, _previous) -> None:
        self._clip_load_button.setEnabled(current is not None)

    def _load_selected_clip(self) -> None:
        item = self._clip_list.currentItem()
        if item is None:
            return
        self._play_clip_entry(item.data(Qt.UserRole))

    def _play_clip_entry(self, entry, *, autoplay: bool = False) -> None:
        """Load and pose one indexed clip. Shared by the browser and the socket-clip pane."""

        if self._session is None or not self._session.has_skeleton:
            self.statusBar().showMessage("Load a character model before a motion clip.")
            return
        from .background import LatestTask
        if getattr(self, "_clip_task", None) is None:
            self._clip_task = LatestTask(self)
            self._clip_task.ready.connect(self._clip_prepared)
        session = self._session
        def work(cancelled, _progress):
            data = read_clip(entry)
            if cancelled():
                return None
            return session, entry, load_clip(data, entry.name), autoplay
        self.statusBar().showMessage(f"Preparing {entry.name}…")
        self._clip_task.submit(work)

    def _clip_prepared(self, result, error):
        if error or result is None:
            self._clip_edit_autoload_entry = None
            if error:
                self.statusBar().showMessage(f"Clip preparation failed: {error}")
            return
        session, entry, clip, autoplay = result
        if self._session is not session:
            self._clip_edit_autoload_entry = None
            return
        matched = coverage(self._session.hierarchy, clip)
        if matched <= 0.0:
            self._clip_edit_autoload_entry = None
            self.statusBar().showMessage(
                f"{entry.name} animates no bone on this rig — it belongs to {entry.rig or 'another rig'}."
            )
            return
        self._stop_playback()
        self._playback.load(clip, entry.name)
        # The animation editor starts from what is playing, and saves over its game path.
        self._playback_entry = entry
        apply_rate = getattr(self, "_apply_speed_preview_rate", None)
        if callable(apply_rate):
            apply_rate()
        self._playback.looping = self._playback_loop_box.isChecked()
        self._playback_slider.blockSignals(True)
        self._playback_slider.setMaximum(max(self._playback.last_frame, 0))
        self._playback_slider.setValue(0)
        self._playback_slider.blockSignals(False)
        self._playback_slider.setEnabled(self._playback.last_frame > 0)
        self._playback_play_button.setEnabled(self._playback.last_frame > 0)
        self._playback_play_button.setText("Play")
        self._playback_rest_button.setEnabled(True)
        self._fit_ground_to_clip(clip)
        # A creature clip such as `cd_boarmimic_*` can match every bone and still look wrong:
        # it folds a human rig onto all fours because that is what the animation says. Name
        # the shape rather than refusing — it is a legitimate thing to want to watch.
        note = "" if matched > 0.99 else f"  ({matched:.0%} of its bones exist on this rig)"
        if not entry.name.startswith(("cd_phm", "cd_phw")) and matched > 0.99:
            note += "  — authored for another character, so the pose will not read as human"
        self.statusBar().showMessage(f"Loaded {entry.name}{note}")
        update_header = getattr(self, "_update_active_move_header", None)
        if callable(update_header):
            tracks = self._built_attr("_combat_timeline").tracks() if self._built_attr("_combat_timeline") is not None else None
            track_clip = (tracks.clip.replace("\\", "/").lower().lstrip("/") if tracks is not None else "")
            if not track_clip or not entry.path.replace("\\", "/").lower().endswith(track_clip):
                update_header(entry.name, f"{clip.duration:.2f}s · Raw clip")
        self._apply_playback_frame()
        update_overlay = getattr(self, "_update_combat_overlay", None)
        if callable(update_overlay):
            update_overlay(sample=True)
        if autoplay:
            self._playback_loop_box.setChecked(True)
            self._on_playback_toggle()
        if getattr(self, "_clip_edit_autoload_entry", None) is entry:
            self._clip_edit_autoload_entry = None
            target = entry.path if entry.path.startswith("character/") else ""
            self._begin_clip_edit(self._playback.clip, entry.name, entry, target, from_game=bool(target))

    def _stop_clip_index(self) -> None:
        """A running table scan must not outlive the window."""

        loop = getattr(self, '_clip_wait_loop', None)
        if loop is not None:
            loop.quit()
        bar = getattr(self, "_clip_progress", None)
        if bar is not None:
            bar.hide()
        timer = self._clip_scan_timer
        self._clip_scan_timer = None
        self._clip_scan = None
        task = getattr(self, '_clip_index_task', None)
        if task is not None:
            task.cancel()
        if timer is not None:
            timer.stop()
            timer.deleteLater()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt virtual
        """Stop the playhead and the indexer before the widgets they touch go away."""

        self._clip_ready_requests = {}
        self._stop_playback()
        self._stop_clip_index()
        index_task = getattr(self, '_clip_index_task', None)
        if index_task is not None:
            index_task.shutdown()
        task = getattr(self, "_clip_task", None)
        if task is not None:
            task.shutdown()
        close_draft = getattr(self, "_close_speed_draft", None)
        if callable(close_draft):
            close_draft()
        drag_timer = getattr(self, "_drag_settle_timer", None)
        if drag_timer is not None:
            drag_timer.stop()
        stop_sounds = getattr(self, "_stop_active_sound_effects", None)
        if callable(stop_sounds):
            stop_sounds()
        else:
            for effect in list(getattr(self, "_active_sound_effects", ()) or ()):
                try:
                    effect.stop()
                    effect.deleteLater()
                except RuntimeError:
                    pass
            if isinstance(getattr(self, "_active_sound_effects", None), list):
                self._active_sound_effects.clear()
        panel = self._built_attr("_audition_panel") if hasattr(self, "_built_attr") else None
        if panel is not None and hasattr(panel, "release_media"):
            panel.release_media()
        for name in ("_stop_loading", "_stop_armour_index", "_stop_carry_index", "_stop_swap",
                     "_stop_animation_editor"):
            stop = getattr(self, name, None)
            if stop is not None:
                stop()
        from .background import LatestTask

        for latest in self.findChildren(LatestTask):
            latest.shutdown()
        super().closeEvent(event)
