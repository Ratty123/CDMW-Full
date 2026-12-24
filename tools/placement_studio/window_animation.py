"""The Animation tab: play a clip on the rig, and retarget the sockets charts drive.

Tier C lives here. The safety rule is enforced as a *filter*, not a validation: only sockets of
the same name length, that some file already defines, are offered — so a retarget that would
change a `.paac` payload's size, or point at a socket nothing defines, cannot be chosen.
"""

from __future__ import annotations

from PySide6.QtGui import QFont
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QListWidget,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from .glossary import MATCH_LABEL
from .clip_names import trimmed
from .layout_util import let_header_shrink as _let_header_shrink


def _fill(box, widget) -> None:
    """Put one widget inside a group box, with no extra padding of its own."""

    layout = QVBoxLayout(box)
    layout.setContentsMargins(6, 4, 6, 6)
    layout.addWidget(widget)


class AnimationTabMixin:
    """Moves & Animation tab and Sequencer timeline switching. Mixed into `PlacementStudioWindow`."""

    def _build_animation_tab(self) -> QWidget:
        """Moves & Animation: unified Moves browser, Event inspector, Animate, and Set Speed."""

        from PySide6.QtWidgets import QFrame, QStackedWidget

        from . import ui_kit as kit

        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        active_bar = QFrame()
        active_bar.setObjectName("movesActiveBar")
        active_row = QHBoxLayout(active_bar)
        active_row.setContentsMargins(8, 6, 8, 4)
        active_row.setSpacing(6)
        active_row.addWidget(kit.caption("Now editing"))
        self._moves_active_label = QLabel("No move or clip selected")
        self._moves_active_label.setObjectName("MovesActiveLabel")
        self._moves_active_label.setWordWrap(False)
        _let_header_shrink(combos=(), labels=(self._moves_active_label,))
        active_row.addWidget(self._moves_active_label, 1)
        self._moves_active_badge = QLabel("")
        self._moves_active_badge.setObjectName("HintLabel")
        self._moves_active_badge.setVisible(False)
        active_row.addWidget(self._moves_active_badge)
        self._moves_foreign_back_button = QPushButton("Back to character")
        self._moves_foreign_back_button.setToolTip("Return from the boss or NPC skeleton to the playable character.")
        self._moves_foreign_back_button.clicked.connect(lambda: getattr(self, "_leave_foreign_rig", lambda: None)())
        self._moves_foreign_back_button.setVisible(bool(getattr(self, "_foreign_rig", "")))
        active_row.addWidget(self._moves_foreign_back_button)
        self._moves_active_bar = active_bar
        active_bar.setVisible(False)
        layout.addWidget(active_bar)

        self._animation_switch = kit.Segmented((
            ("moves", "Moves", "Pick any playable moveset, boss/NPC action chart, or raw .paa clip."),
            ("event", "Event", "Inspect and edit the selected timeline bar, window, sound, or VFX."),
            ("animate", "Animate",
             "Edit the animation clip or make a new one: pose bones, IK reach, retime, mirror, "
             "borrow body parts, join clips, or work in Blender."),
            ("speed", "Set Speed",
             "Scale playback speed across a whole moveset, per move kind, or in batch."),
        ), pages=True)
        switch_row = kit.row(self._animation_switch, stretch=True)
        switch_row.layout().setContentsMargins(4, 0, 4, 4)
        layout.addWidget(switch_row)
        self._animation_stack = QStackedWidget()
        self._animation_stack.addWidget(self._build_moves_browser_page())
        self._animation_stack.addWidget(self._build_combat_inspector_page())
        self._animation_stack.addWidget(self._tab_page("edit"))
        self._animation_stack.addWidget(self._build_speed_page())
        layout.addWidget(self._animation_stack, 1)
        self._animation_switch.changed.connect(self._on_animation_page_changed)
        seq = getattr(self, "_sequencer_layout", None)
        if seq is not None:
            seq.addWidget(self._build_combat_footer(), 1)
        else:
            self._view_footer.addWidget(self._build_combat_footer())

        # Kept so `_on_tab_changed_for_clips` can recognise this tab by identity, and start
        # the clip index only when needed.
        self._animation_page = page
        return page

    def _animations_tab_built(self) -> None:
        """Catch the new page up on what the clip index did while the tab was closed."""

        if self.clip_index_ready:
            self._populate_clip_rigs()
        if self._clip_list_stale:
            note = self._clip_note_pending
            self._refresh_clip_list()
            if note:
                self._clip_status.setText(note)
                self._clip_note_pending = note
        if getattr(self, "_moves_source_switch", None) is not None:
            source = self._moves_source_switch.value()
            if source in ("playable", "charts"):
                self._charts_page_shown()
            elif source == "clips":
                self._ensure_clip_index()
        sync_header = getattr(self, "_sync_header_context", None)
        if callable(sync_header):
            sync_header()

    def _build_replace_draws_page(self) -> QWidget:
        from . import ui_kit as kit

        page = kit.InspectorPage()
        swap = kit.Form()
        swap.add_wide(kit.hint(
            "For a weapon moved to another spot: take the draws and put-aways of a weapon "
            "carried there. You see every file it would change before anything changes."))
        swap.add_wide(kit.row(self._carry_swap))
        page.add(kit.Section("Use another weapon's draws", swap))
        fit = kit.Form()
        fit.add_wide(kit.row(self._carry_match))
        self._carry_status.setObjectName("HintLabel")
        self._carry_status.setWordWrap(True)
        fit.add_wide(self._carry_status)
        page.add(kit.Section("Which draws fit each spot", fit))
        return page

    def _on_animation_page_changed(self, value: str) -> None:
        if value == "animate":
            self._ensure_tab("edit")
        index = {"moves": 0, "event": 1, "animate": 2, "speed": 3}.get(value, 0)
        self._animation_stack.setCurrentIndex(index)
        self._sync_view_footer()
        update_guide = getattr(self, "_update_workflow_guide", None)
        if callable(update_guide):
            update_guide()
        editor_changed = getattr(self, "_on_animation_editor_tab_changed", None)
        if callable(editor_changed):
            editor_changed()
        if value == "speed":
            self._speed_page_shown()
        elif value == "moves":
            switch = self.__dict__.get("_moves_source_switch")
            source = switch.value() if switch is not None else "playable"
            if source in ("playable", "charts"):
                self._charts_page_shown()
            elif source == "clips":
                self._ensure_clip_index()

    def _show_animation_page(self, value: str) -> None:
        if value in ("replace", "timing"):
            show_carry = getattr(self, "show_carry_page", None)
            if callable(show_carry):
                show_carry(value)
            return
        if value == "browse":
            self._animation_switch.set_value("moves")
            self._on_animation_page_changed("moves")
            show_source = getattr(self, "_show_moves_source", None)
            if callable(show_source):
                show_source("clips")
            return
        if value == "charts":
            self._animation_switch.set_value("moves")
            self._on_animation_page_changed("moves")
            show_source = getattr(self, "_show_moves_source", None)
            if callable(show_source):
                show_source("charts")
            return
        if value == "edit":
            value = "animate"
        self._animation_switch.set_value(value)
        self._on_animation_page_changed(value)

    def show_animate_page(self) -> None:
        """Open Moves & Animation > Animate."""

        self._ensure_tab("animations")
        page = self._tab_page("animations")
        if page is not None:
            self._lower.setCurrentWidget(page)
        self._show_animation_page("animate")

    def _sync_view_footer(self) -> None:
        """Sync the bottom Sequencer Dock (Moves & Animation) and GapPlot (Carry & Fit > Timing)."""

        anim_page = self._built_attr("_animation_page")
        on_moves_anim = anim_page is not None and self._lower.currentWidget() is anim_page
        dock = getattr(self, "_sequencer_dock", None)
        if dock is not None:
            dock.setVisible(on_moves_anim)

        footer = self._built_attr("_combat_footer")
        if footer is not None:
            footer.setVisible(self._combat_footer_wanted())

        stack = self._built_attr("_animation_stack")
        timeline = self._built_attr("_key_timeline")
        if timeline is not None:
            on_animate = stack is not None and stack.currentIndex() == 2
            editing_clip = getattr(self, "_clip_edit", None) is not None
            collapsed = bool(getattr(self, "_timeline_collapsed", False))
            timeline.setVisible(bool(on_moves_anim and (on_animate or editing_clip) and not collapsed))

        plot = self._built_attr("_timing_plot")
        if plot is not None:
            carry_page = getattr(self, "_carry_tab_page", None)
            carry_switch = getattr(self, "_carry_fit_switch", None)
            on_timing = (
                carry_page is not None
                and self._lower.currentWidget() is carry_page
                and carry_switch is not None
                and carry_switch.value() == "timing"
            )
            plot.setVisible(on_timing)

    def _build_chart_tab(self, mono: QFont) -> QWidget:
        """Advanced: which charts drive an attach point, and pointing them at another one."""

        from . import ui_kit as kit

        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        intro = QLabel(
            "Action charts decide which animation plays when, and which attach point it "
            "moves. Most changes never need this: use Carry and Animations first."
        )
        intro.setObjectName("HintLabel")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        # The retarget controls are a separate job from reading a chart, and unlabelled they
        # read as more settings. A slim row keeps the full vertical height for the lists below.
        retarget_box = QWidget()
        retarget_box.setToolTip(
            "Rewrites which socket an action chart drives — only possible between names of "
            "the same length, because the file stores them with their length."
        )
        row = QGridLayout(retarget_box)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        row.setColumnStretch(1, 1)
        row.addWidget(kit.caption("Attach point"), 0, 0)
        self._chart_socket_box = QComboBox()
        self._chart_socket_box.currentIndexChanged.connect(self._refresh_retarget_targets)
        self._chart_socket_box.currentIndexChanged.connect(self._refresh_socket_clips)
        row.addWidget(self._chart_socket_box, 0, 1, 1, 2)

        row.addWidget(kit.caption("Use instead"), 1, 0)
        self._retarget_box = QComboBox()
        row.addWidget(self._retarget_box, 1, 1)

        self._retarget_button = QPushButton("Apply")
        self._retarget_button.clicked.connect(self._apply_retarget)
        row.addWidget(self._retarget_button, 1, 2)

        # Socket names are long and a combo asks to be as wide as its longest entry; only the
        # combos give way, so the button never leaves the row.
        _let_header_shrink(combos=(self._chart_socket_box, self._retarget_box), labels=())

        self._chart_view = QPlainTextEdit()
        self._chart_view.setReadOnly(True)
        self._chart_view.setFont(mono)

        socket_box = QGroupBox("Animations that use this attach point")
        socket_box.setToolTip(
            f"Needs {MATCH_LABEL}. These are the clips a chart names alongside this socket."
        )
        _fill(socket_box, self._build_socket_clips_pane())

        chart_box = QGroupBox("Action chart contents")
        chart_box.setToolTip("The raw sockets and clips named by the loaded charts.")
        _fill(chart_box, self._chart_view)

        panes = QSplitter(Qt.Vertical)
        panes.addWidget(socket_box)
        panes.addWidget(chart_box)
        panes.setChildrenCollapsible(False)
        panes.setStretchFactor(0, 3)
        panes.setStretchFactor(1, 2)

        retarget_box.setMaximumHeight(retarget_box.sizeHint().height())
        layout.addWidget(retarget_box)
        layout.addWidget(panes, 1)
        return page

    def _build_socket_clips_pane(self) -> QWidget:
        """Which animations a placement implies.

        Move a weapon and the draw has to change with it. A chart names both the socket it
        routes through and the clips it plays, so the set is a lookup rather than a guess.
        """

        pane = QWidget()
        column = QVBoxLayout(pane)
        column.setContentsMargins(0, 0, 0, 0)
        self._socket_clips_label = QLabel("Select a socket to see the animations routed through it")
        self._socket_clips_label.setWordWrap(True)
        column.addWidget(self._socket_clips_label)
        self._socket_clips_list = QListWidget()
        self._socket_clips_list.setSelectionMode(QAbstractItemView.SingleSelection)
        self._socket_clips_list.setUniformItemSizes(True)
        self._socket_clips_list.itemDoubleClicked.connect(self._play_socket_clip)
        column.addWidget(self._socket_clips_list, 1)
        return pane

    def _animation_sets(self):
        """Return only indexes prepared from the current chart payloads."""

        from .animation_sets import AnimationSetIndex

        if not self._ensure_chart_indexes():
            return AnimationSetIndex()
        return self._animation_sets_cache

    def _refresh_socket_clips(self) -> None:
        from .animation_sets import summarise

        socket = self._chart_socket_box.currentData() or ""
        index = self._animation_sets()
        clips = index.clips_for_socket(socket) if socket else []
        charts = index.charts_for_socket(socket) if socket else []
        listing = self._socket_clips_list
        model = listing.model()
        current = [model.index(row, 0).data(Qt.UserRole) for row in range(model.rowCount())]
        # Socket geometry and its history do not change chart associations. Keep
        # those Qt-owned rows and the selected clip instead of destroying them
        # on every nudge, Undo and Redo.
        if current != clips:
            # Rows are written through the model, never as Python item wrappers. Clearing a
            # list whose rows each held a wrapper crashed the process (an access violation
            # inside clear()) when the charts landed while the cold-cache scans were running.
            listing.clear()
            listing.addItems([trimmed(clip) for clip in clips])
            for row, clip in enumerate(clips):
                index = model.index(row, 0)
                # Playback needs the full stem, not the trimmed display text.
                model.setData(index, clip, Qt.UserRole)
                model.setData(index, f"{clip}\n\nDouble-click to play this clip on the rig",
                              Qt.ToolTipRole)
        self._socket_clips_label.setText(summarise(socket, clips, charts))

    def _play_socket_clip(self, item) -> None:
        """Play a clip named by the charts, resolved through the browser's index."""

        stem = item.data(Qt.UserRole) or item.text()
        self._when_clips_ready('socket-play', lambda: self._play_socket_stem(stem))

    def _play_socket_stem(self, stem):
        found, _total = self._clip_index.filter(text=stem, include_lod=False, limit=32)
        exact = next((entry for entry in found if entry.name == stem), None)
        if exact is None:
            self.statusBar().showMessage(
                f"{stem} is named by a chart but is not in the indexed clips"
            )
            return
        self._play_clip_entry(exact)

    def _chart_index(self):
        from .animation import ChartIndex
        if not self._ensure_chart_indexes():
            return ChartIndex()
        return self._chart_index_cache

    def _ensure_chart_indexes(self):
        from .loading import prepare_charts
        if self._edits is None:
            return False
        # Bytes are immutable. Retained snapshots detect undo/redo and an edit with the
        # same command count, without hashing all chart payloads on every refresh.
        sources = tuple((path, self._edits.chart_bytes(path) or b"")
                        for path in self._edits.charts())
        if sources == getattr(self, '_chart_sources_ready', None):
            if getattr(self, '_background_loading', False):
                if sources != getattr(self, '_chart_sources_requested', None):
                    task = getattr(self, '_chart_task', None)
                    if task is not None:
                        task.cancel()
                    self._chart_sources_requested = sources
                self._set_chart_pickers_enabled(socket=True)
            return True
        if not getattr(self, '_background_loading', False):
            self._chart_index_cache, self._animation_sets_cache = prepare_charts(
                sources, lambda: False, lambda *_: None)
            self._chart_sources_ready = sources
            return True
        if sources == getattr(self, '_chart_sources_requested', None):
            return False
        from .background import LatestTask
        if getattr(self, '_chart_task', None) is None:
            self._chart_task = LatestTask(self)
            self._chart_task.setObjectName('chart_preparation')
            self._chart_task.ready.connect(self._charts_prepared)
        self._chart_sources_requested = sources
        self._set_chart_pickers_enabled(socket=False, retarget=False)
        self._chart_task.submit(lambda cancelled, progress:
                                (sources, prepare_charts(sources, cancelled, progress)))
        return False

    def _charts_prepared(self, value, error):
        if error or value is None:
            self._chart_sources_requested = None
            self._set_chart_pickers_enabled(socket=True)
            self.statusBar().showMessage(error)
            return
        sources, result = value
        current = tuple((path, self._edits.chart_bytes(path) or b"")
                        for path in self._edits.charts())
        if sources != current:
            self._ensure_chart_indexes()
            return
        if result is None:
            self._chart_sources_requested = None
            self._set_chart_pickers_enabled(socket=True)
            return
        self._chart_index_cache, self._animation_sets_cache = result
        self._chart_sources_ready = sources
        self._set_chart_pickers_enabled(socket=True)
        self._refresh_animation()

    def _set_chart_pickers_enabled(self, *, socket=None, retarget=None) -> None:
        """Advanced > Action charts' pickers, once that page is built (it catches up then)."""

        for name, enabled in (("_chart_socket_box", socket), ("_retarget_button", retarget)):
            widget = self._built_attr(name)
            if widget is not None and enabled is not None:
                widget.setEnabled(enabled)

    def _refresh_animation(self) -> None:
        if self._edits is None:
            return
        if not self._ensure_chart_indexes():
            return
        if not self._tab_built("advanced"):
            return  # the charts are ready; Advanced lists them when it is built
        index = self._chart_index()
        model = self._session.model if self._session else ""

        # Restore by data, not by display text: the label carries a chart count that changes
        # as edits land, so a text match would silently drop the user's selection.
        current = self._chart_socket_box.currentData()
        self._chart_socket_box.blockSignals(True)
        self._chart_socket_box.clear()
        for name, count in index.sockets_for(model=model).items():
            self._chart_socket_box.addItem(f"{name}  ({count} chart(s))", name)
        if current:
            position = self._chart_socket_box.findData(current)
            if position >= 0:
                self._chart_socket_box.setCurrentIndex(position)
        self._chart_socket_box.blockSignals(False)
        self._refresh_socket_clips()

        lines = [f"{len(index)} action chart(s) loaded", ""]
        for chart in index.charts():
            lines.append(f"{chart.game_path}")
            lines.append(f"   {chart.size:,}B   group={chart.group}   model={chart.model}")
            for name in chart.names:
                lines.append(f"      {name}  at {list(chart.offsets(name))}")
            lines.append("")
        self._chart_view.setPlainText("\n".join(lines))
        self._refresh_retarget_targets()

    def _refresh_retarget_targets(self) -> None:
        """Offer only same-length, already-defined sockets — the length rule as a filter."""

        from .animation import retarget_candidates

        self._retarget_box.clear()
        old_name = self._chart_socket_box.currentData()
        if not old_name or self._edits is None:
            self._retarget_button.setEnabled(False)
            return
        candidates = retarget_candidates(
            old_name, defined_sockets=self._edits.defined_sockets()
        )
        for name in candidates:
            self._retarget_box.addItem(name, name)
        enabled = bool(candidates)
        self._retarget_button.setEnabled(enabled)
        if not enabled:
            self._retarget_box.addItem(
                f"(no defined socket of length {len(old_name)} — create one first)", None
            )

    def _apply_retarget(self) -> None:
        if self._edits is None:
            return
        old_name = self._chart_socket_box.currentData()
        new_name = self._retarget_box.currentData()
        if not old_name or not new_name:
            return
        self._retarget_between(old_name, new_name)
