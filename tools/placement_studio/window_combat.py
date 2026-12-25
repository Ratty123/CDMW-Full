"""Motion & Combat's combat panels: the Combat Timeline, the Inspector, the Combo Graph and All charts.

Under the 3D view, beside the Inspector, the Combat Timeline (`combat_timeline.py`) shows the
chosen move's events and windows with the playback's playhead. It replaces the gap plot and
the key timeline while Moves & Speed > Speed or All charts is open (`_sync_view_footer`).
A drag queues a retime in the Motion & Combat draft; the Inspector edits a bar's payload
fields, copying a shared event for this move only unless "Apply to all" is chosen; sound bars
can be auditioned. The centre view switches between the 3D view, the Combo Graph
(`combo_graph.py`) and both.

Charts, skeletons, sound names and audio come from the host (`MotionServices`) on workers;
standalone, these panels say they need CDMW's archives. Overlays are what is decoded: the
path a hand socket travels during an attack window, a highlight inside one, and markers where
events place things. Nothing here is proven in game.
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QScrollArea,
    QScrollBar,
    QSizePolicy,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .combat_timeline import CombatTimeline
from .combat_tracks import animation_tracks, chart_insert_templates, insert_edit
from .combo_graph import ComboGraphPanel, graph_model

#: The hand socket whose path is drawn during attack windows.
SWEEP_SOCKET = "RHand_Socket"
SWEEP_SAMPLES = 12
_MAX_ACTIVE_SOUND_EFFECTS = 16
_PATH_ROLE = Qt.ItemDataRole.UserRole + 7


class ViewBesideGraph(QSplitter):
    """The 3D view and the Combo Graph: beside each other where both have room, else one above the other.

    Each way starts with equal halves and keeps the sizes dragged for it.
    """

    BESIDE = 1090  # Half of it holds the three columns of the graph at their least width.

    def __init__(self) -> None:
        super().__init__(Qt.Horizontal)
        self.setObjectName("motionCombatViewAndGraph")
        self.setChildrenCollapsible(False)

    def _room_beside(self) -> bool:
        """Equal halves cut nothing in either of the two, whatever the text size."""

        widest = max((max(child.minimumSizeHint().width(), child.minimumWidth())
                      for child in map(self.widget, range(self.count()))), default=0)
        return self.width() >= max(self.BESIDE, 2 * widest + self.handleWidth())

    def share_out(self) -> None:
        from cdmw.ui.layout_persistence import restore_splitter_layout

        orientation = Qt.Horizontal if self._room_beside() else Qt.Vertical
        if orientation != self.orientation():
            self.setOrientation(orientation)
        if not restore_splitter_layout(self):
            length = self.width() if orientation == Qt.Horizontal else self.height()
            self.setSizes([max(1, length // 2)] * self.count())

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        if (self.orientation() == Qt.Horizontal) != self._room_beside():
            self.share_out()


class MotionCombatMixin:
    """Mixed into `PlacementStudioWindow`."""

    def _init_combat_state(self) -> None:
        self._combat_path = ""
        self._combat_label = ""
        self._combat_data: Optional[bytes] = None
        self._combat_chart = None
        self._combat_names = None
        self._combat_clip = ""
        self._combat_animations: tuple = ()
        self._combat_task = None
        self._audition_task = None
        self._catalog: tuple = ()
        self._catalog_task = None
        self._rig_task = None
        self._foreign_rig = ""
        self._combat_shipped: Optional[bytes] = None
        self._combat_sweep: tuple = ()
        self._pending_chart = ""
        self._pending_autoplay_chart = ""
        self._pending_chart_play = None
        self._sound_wav_cache: dict[int, object] = {}
        self._sound_decoding: set[int] = set()
        self._sound_failed_keys: set[int] = set()
        self._sound_prefetch_task = None
        self._active_sound_effects: list = []
        self._combat_sound_catalog_cache = None
        self._undo_context_stack: list[str] = []
        self._combat_redo: dict[str, list[dict]] = {}
        self._duration_sync_dismissed: Optional[tuple] = None
        self._timeline_collapsed = False

    # ── construction (called from Moves & Animation builder) ────────

    def _build_combat_footer(self) -> QWidget:
        from . import ui_kit as kit

        footer = QWidget()
        footer.setObjectName("combatFooter")
        col = QVBoxLayout(footer)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(2)

        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.setSpacing(6)

        self._combat_add_button = QToolButton()
        self._combat_add_button.setObjectName("combatAddButton")
        self._combat_add_button.setText("+ Add at playhead")
        self._combat_add_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._combat_add_button.setToolTip(
            "Insert a frame event or window (copied from a safe template in this chart) at the playhead."
        )
        self._combat_add_menu = QMenu(self._combat_add_button)
        self._combat_add_menu.aboutToShow.connect(self._populate_combat_add_menu)
        self._combat_add_button.setMenu(self._combat_add_menu)
        self._combat_add_button.setEnabled(False)
        toolbar.addWidget(self._combat_add_button)

        self._timeline_show_empty_box = QCheckBox("Show all lanes")
        self._timeline_show_empty_box.setChecked(False)
        self._timeline_show_empty_box.setToolTip("Show tracks that have no bars in the selected move.")
        self._timeline_show_empty_box.toggled.connect(
            lambda checked: self._combat_timeline.set_show_empty_lanes(bool(checked))
        )
        toolbar.addWidget(self._timeline_show_empty_box)

        self._timeline_unit_switch = kit.Segmented((
            ("seconds", "Seconds", "Show the timeline ruler in seconds."),
            ("frames", "Frames", "Show the timeline ruler in 30 fps frames."),
        ), value="seconds")
        self._timeline_unit_switch.changed.connect(self._on_timeline_unit_changed)
        toolbar.addWidget(self._timeline_unit_switch)

        toolbar.addStretch(1)

        self._timeline_zoom_out = QToolButton()
        self._timeline_zoom_out.setText("−")
        self._timeline_zoom_out.setToolTip("Zoom timeline out.")
        self._timeline_zoom_out.clicked.connect(
            lambda: self._combat_timeline.set_zoom(self._combat_timeline.zoom() / 1.4)
        )
        self._timeline_zoom_label = QLabel("1.0×")
        self._timeline_zoom_label.setObjectName("HintLabel")
        self._timeline_zoom_in = QToolButton()
        self._timeline_zoom_in.setText("+")
        self._timeline_zoom_in.setToolTip("Zoom timeline in.")
        self._timeline_zoom_in.clicked.connect(
            lambda: self._combat_timeline.set_zoom(self._combat_timeline.zoom() * 1.4)
        )
        self._timeline_zoom_reset = QToolButton()
        self._timeline_zoom_reset.setText("Fit")
        self._timeline_zoom_reset.setToolTip("Reset timeline zoom to full clip.")
        self._timeline_zoom_reset.clicked.connect(lambda: self._combat_timeline.set_zoom(1.0))
        self._timeline_collapse_button = kit.tool("Hide", "Hide")
        self._timeline_collapse_button.clicked.connect(self._toggle_timeline_collapse)
        toolbar.addWidget(self._timeline_zoom_out)
        toolbar.addWidget(self._timeline_zoom_label)
        toolbar.addWidget(self._timeline_zoom_in)
        toolbar.addWidget(self._timeline_zoom_reset)
        toolbar.addWidget(self._timeline_collapse_button)
        col.addLayout(toolbar)

        self._duration_sync_bar = QFrame()
        self._duration_sync_bar.setObjectName("DurationSyncBar")
        self._duration_sync_bar.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        sync_row = QHBoxLayout(self._duration_sync_bar)
        sync_row.setContentsMargins(6, 2, 6, 2)
        sync_row.setSpacing(6)
        self._duration_sync_label = QLabel("")
        self._duration_sync_label.setObjectName("HintLabel")
        self._duration_sync_end_button = QPushButton("Update move end time")
        self._duration_sync_end_button.setToolTip(
            "Set this animation's chart end time to match the edited clip length."
        )
        self._duration_sync_end_button.clicked.connect(self._apply_duration_sync_end)
        self._duration_sync_scale_button = QPushButton("Scale events && windows")
        self._duration_sync_scale_button.setToolTip(
            "Scale this move's events, windows, and end time proportionally to match the new clip length."
        )
        self._duration_sync_scale_button.clicked.connect(self._apply_duration_sync_scale)
        self._duration_sync_dismiss_button = QPushButton("Dismiss")
        self._duration_sync_dismiss_button.clicked.connect(self._dismiss_duration_sync)
        sync_row.addWidget(self._duration_sync_label, 1)
        sync_row.addWidget(self._duration_sync_end_button)
        sync_row.addWidget(self._duration_sync_scale_button)
        sync_row.addWidget(self._duration_sync_dismiss_button)
        self._duration_sync_bar.setVisible(False)
        col.addWidget(self._duration_sync_bar)

        from .blend_advice import BlendTimingLabel

        self._combat_blend_timing = BlendTimingLabel()
        col.addWidget(self._combat_blend_timing)

        self._combat_timeline = CombatTimeline()
        self._combat_timeline.set_show_empty_lanes(False)
        self._combat_timeline.seek_requested.connect(self._on_combat_seek)
        self._combat_timeline.bar_selected.connect(self._on_combat_bar_clicked)
        self._combat_timeline.bar_retimed.connect(self._on_combat_retimed)
        self._combat_timeline.bar_slid.connect(self._on_combat_slid)
        self._combat_timeline.audition_requested.connect(self._audition_bar)
        self._combat_timeline.view_changed.connect(self._on_timeline_view_changed)
        self._combat_timeline_scroll = QScrollArea()
        self._combat_timeline_scroll.setWidgetResizable(True)
        self._combat_timeline_scroll.setFrameShape(QFrame.NoFrame)
        self._combat_timeline_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._combat_timeline_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._combat_timeline_scroll.setMinimumHeight(84)
        self._combat_timeline_scroll.setWidget(self._combat_timeline)
        col.addWidget(self._combat_timeline_scroll, 1)

        self._timeline_hscroll = QScrollBar(Qt.Orientation.Horizontal)
        self._timeline_hscroll.setRange(0, 0)
        self._timeline_hscroll.setVisible(False)
        self._timeline_hscroll.valueChanged.connect(self._on_timeline_hscroll)
        col.addWidget(self._timeline_hscroll)

        footer.setVisible(False)
        self._combat_footer = footer
        return footer

    def _toggle_timeline_collapse(self) -> None:
        from cdmw.services.active_ui_translation import translate_active_ui_text

        collapsed = not bool(getattr(self, "_timeline_collapsed", False))
        self._timeline_collapsed = collapsed
        scroll = self.__dict__.get("_combat_timeline_scroll")
        if scroll is not None:
            scroll.setVisible(not collapsed)
        hscroll = self.__dict__.get("_timeline_hscroll")
        if hscroll is not None:
            hscroll.setVisible(not collapsed and hscroll.maximum() > 0)
        dock = getattr(self, "_sequencer_dock", None)
        if dock is not None:
            if collapsed:
                dock.setMinimumHeight(28)
                dock.setMaximumHeight(28)
            else:
                dock.setMinimumHeight(110)
                dock.setMaximumHeight(16777215)
        btn = self.__dict__.get("_timeline_collapse_button")
        if btn is not None:
            label = translate_active_ui_text("Show" if collapsed else "Hide")
            btn.setText(label)
            btn.setToolTip(label)
        sync_footer = getattr(self, "_sync_view_footer", None)
        if callable(sync_footer):
            sync_footer()

    def _build_charts_page(self) -> QWidget:
        """Moves & Speed > All charts: every action chart, bosses and NPCs included."""

        from . import ui_kit as kit
        from .layout_util import let_header_shrink

        page = QWidget()
        page.setObjectName("allChartsPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)
        intro = QLabel("Every action chart in the game, with the skeleton its moves play on. Kliff and Damiane "
                       "keep Carry & Fit; other rigs play skeleton-only.")
        intro.setObjectName("HintLabel")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self._charts_filter = QLineEdit()
        self._charts_filter.setPlaceholderText("Filter charts")
        self._charts_filter.textChanged.connect(self._filter_charts)
        layout.addWidget(self._charts_filter)
        self._charts_list = QListWidget()
        self._charts_list.currentItemChanged.connect(lambda item, _old: self._open_catalog_item(item))
        layout.addWidget(self._charts_list, 1)
        self._charts_animation_box = QComboBox()
        self._charts_animation_box.currentIndexChanged.connect(self._on_chart_animation_chosen)
        let_header_shrink(combos=(self._charts_animation_box,))
        self._charts_play_button = QPushButton("Play in 3D")
        self._charts_play_button.clicked.connect(self._play_chart_animation)
        self._charts_back_button = QPushButton("Back to the character")
        self._charts_back_button.clicked.connect(self._leave_foreign_rig)
        self._charts_back_button.setVisible(False)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.addWidget(self._charts_animation_box, 1)
        row.addWidget(self._charts_play_button)
        row.addWidget(self._charts_back_button)
        layout.addLayout(row)
        self._charts_status = kit.AutoHideHint("")
        layout.addWidget(self._charts_status)
        return page

    def _build_centre_view(self, viewport: QWidget) -> QWidget:
        """The 3D view and the Combo Graph side by side; the view toolbar's switch shows one or both."""

        self._combo_graph_panel = ComboGraphPanel()
        self._combo_graph = self._combo_graph_panel.graph
        self._combo_graph.node_selected.connect(self._on_combo_node)
        self._combo_graph.wire_selected.connect(self._on_combo_wire_selected)
        self._combo_graph.branch_retarget_requested.connect(self._on_branch_retarget_requested)
        self._centre_splitter = ViewBesideGraph()
        self._centre_splitter.addWidget(viewport)
        self._centre_splitter.addWidget(self._combo_graph_panel)
        for index in range(2):
            self._centre_splitter.setStretchFactor(index, 1)
        self._combo_graph_panel.setVisible(False)
        return self._centre_splitter

    def _build_centre_switch(self):
        from . import ui_kit as kit

        switch = kit.Segmented((
            ("viewport", "Viewport", "The 3D view."),
            ("graph", "Combo Graph", "The chart's nodes and what is known about its branches."),
            ("split", "Split", "The 3D view and the Combo Graph side by side."),
        ), value="viewport")
        switch.changed.connect(self.set_centre_view)
        self._centre_switch = switch
        return switch

    def set_centre_view(self, mode: str) -> None:
        panel = self.__dict__.get("_combo_graph_panel") or getattr(self, "_combo_graph", None)
        if panel is None:
            return
        self._playback_paint_pending = False
        self._viewport.setVisible(mode in ("viewport", "split"))
        panel.setVisible(mode in ("graph", "split"))
        splitter = self.__dict__.get("_centre_splitter")
        if mode == "split" and splitter is not None:
            splitter.share_out()
        switch = getattr(self, "_centre_switch", None)
        if switch is not None and switch.value() != mode:
            switch.set_value(mode)

    # ── footer visibility ───────────────────────────────────────────

    def _combat_footer_wanted(self) -> bool:
        from .layout_util import is_current_page

        page = self._built_attr("_animation_page")
        return bool(page is not None and is_current_page(page) and self._lower.currentWidget() is page)

    # ── loading a chart ─────────────────────────────────────────────

    def _services(self):
        return getattr(self, "_motion_services", None)

    def _run_combat_job(self, attribute: str, name: str, work, ready) -> None:
        from .background import LatestTask

        task = getattr(self, attribute, None)
        if task is None:
            task = LatestTask(self)
            task.setObjectName(name)
            task.ready.connect(ready)
            setattr(self, attribute, task)
        task.submit(work)
        sync = getattr(self, "_sync_loading_state", None)
        if callable(sync):
            sync()

    def load_combat_chart(self, path: str, *, clip: str = "", animation: Optional[int] = None,
                          label: str = "") -> bool:
        """Read ``path`` on a worker and show the animation that plays ``clip`` (or ``animation``)."""

        services = self._services()
        reader = getattr(services, "read_file", None)
        if not callable(reader) or not path:
            self._combat_say("The combat timeline needs CDMW's game archives.")
            return False
        names_job = getattr(services, "sound_names", None)
        job, names = reader(path), (names_job() if callable(names_job) else (lambda: None))
        self._combat_say("Reading the chart's events…")

        def work(cancelled, _progress):
            data = job()
            if cancelled() or data is None:
                return None
            return path, label or path.rsplit("/", 1)[-1], data, names(), clip, animation

        self._run_combat_job("_combat_task", "combat_chart", work, self._combat_chart_ready)
        return True

    def _combat_follow_move(self, clip: str) -> None:
        """The Speed page chose a move: show its animation of the open set on the timeline."""

        workspace = getattr(self, "_speed_workspace", None)
        state = workspace.state() if workspace is not None and hasattr(workspace, "state") else {}
        path = str(state.get("set") or "")
        if not path:
            return
        if path.lower() == self._combat_path.lower() and self._combat_shipped is not None:
            self._combat_clip = clip
            self._rebuild_combat(None)
            return
        self.load_combat_chart(path, clip=clip, label=str(state.get("set_label") or ""))

    def _combat_chart_ready(self, result, error) -> None:
        sync = getattr(self, "_sync_loading_state", None)
        if error or result is None:
            self._combat_say(f"The chart could not be read: {error}" if error else "The game holds no such chart.")
            if callable(sync):
                sync()
            return
        path, label, data, names, clip, animation = result
        path_changed = path.lower() != str(self._combat_path or "").lower()
        if path_changed and animation is None and not clip:
            animation = 0
        self._combat_path, self._combat_label, self._combat_names = path, label, names
        self._combat_shipped = data
        self._combat_clip = clip
        self._rebuild_combat(animation)
        if str(getattr(self, "_pending_autoplay_chart", "") or "").lower() == path.lower():
            self._pending_autoplay_chart = ""
            self._play_chart_path_in_3d(path)
        if callable(sync):
            sync()

    def _rebuild_combat(self, animation: Optional[int] = None) -> None:
        """Tracks for the current chart as the draft's queued edits leave it."""

        from cdmw.core.action_chart_binary import ActionChartError
        from cdmw.services.action_chart_edit_service import load_editable_chart
        from cdmw.services.motion_mod_compose import draft_chart_view

        shipped = getattr(self, "_combat_shipped", None)
        if shipped is None:
            return
        draft = self._motion_draft()
        entry = draft.combat.get(self._combat_path.replace("\\", "/").strip("/").lower()) if draft else None
        try:
            data = draft_chart_view(shipped, self._combat_path, entry)
            chart = load_editable_chart(data, self._combat_path)
        except (ActionChartError, ValueError) as exc:
            self._combat_say(f"A queued edit no longer applies to this chart: {exc}")
            data, chart = shipped, load_editable_chart(shipped, self._combat_path)
        self._combat_data, self._combat_chart = data, chart
        wanted = self._combat_clip.replace("\\", "/").lower()
        playing = tuple(info.index for info in chart.animations
                        if wanted and chart.clip_name(info).replace("\\", "/").lower().endswith(wanted.lstrip("/")))
        self._combat_animations = playing
        if animation is None:
            animation = playing[0] if playing else (self._combat_current_animation() if chart.animations else -1)
        self._show_combat_animation(animation)
        graph = getattr(self, "_combo_graph", None)
        if graph is not None:
            graph.set_model(graph_model(chart, self._combat_data))
            if animation is not None and animation >= 0:
                graph.select_animation(animation)
        self._fill_chart_animations(chart, animation)
        refresh_playable = getattr(self, "_refresh_playable_move_list", None)
        if callable(refresh_playable):
            refresh_playable(chart, animation)
        fill_blends = getattr(self, "_fill_blend_choices", None)
        if fill_blends is not None:
            fill_blends()
        refresh_history = getattr(self, "_refresh_history_buttons", None)
        if callable(refresh_history):
            refresh_history()

    def _combat_current_animation(self) -> int:
        tracks = self._combat_timeline.tracks() if hasattr(self, "_combat_timeline") else None
        if tracks is not None and self._combat_chart is not None and tracks.animation < len(self._combat_chart.animations):
            return tracks.animation
        return 0

    def _show_combat_animation(self, animation: Optional[int]) -> None:
        self._stop_active_sound_effects()
        chart, data = self._combat_chart, self._combat_data
        self._refresh_combat_blend_timing(animation)
        if chart is None or animation is None or not 0 <= animation < len(chart.animations):
            self._combat_timeline.set_tracks(None)
            if "_combat_field_box" in self.__dict__:
                self._show_combat_bar(self._combat_timeline.selected())
            add_btn = self.__dict__.get("_combat_add_button")
            if add_btn is not None:
                add_btn.setEnabled(False)
            self._combat_say("")
            self._combat_sweep = ()
            viewport = getattr(self, "_viewport", None)
            if viewport is not None:
                viewport.set_combat_overlay((), active=False, markers={}, label="", fx_events=())
            update_header = getattr(self, "_update_active_move_header", None)
            if callable(update_header):
                update_header(self._combat_label or "No move selected", "")
            self._check_duration_sync()
            return
        tracks = animation_tracks(chart, data, animation, names=self._combat_names)
        self._combat_timeline.set_tracks(tracks)
        if "_combat_field_box" in self.__dict__:
            self._show_combat_bar(self._combat_timeline.selected())
        add_btn = self.__dict__.get("_combat_add_button")
        if add_btn is not None:
            add_btn.setEnabled(True)
        others = len(self._combat_animations) - 1
        clip_name = tracks.clip.rsplit("/", 1)[-1]
        summary = f"{self._combat_label}: {clip_name} (anim {animation})"
        if others > 0:
            summary += f" · +{others} linked"
        self._combat_say(summary)
        label_widget = self.__dict__.get("_combat_status")
        if label_widget is not None:
            detail_lines = [f"{self._combat_label}: animation {animation} ({tracks.clip})"]
            if others > 0:
                detail_lines.append(f"{others} other animation(s) of this chart play this move.")
            detail_lines.extend(tracks.notes)
            label_widget.setToolTip("\n".join(detail_lines))
        self._sync_combat_speed_profile()
        self._prefetch_combat_sounds(tracks)
        self._update_combat_overlay()
        update_header = getattr(self, "_update_active_move_header", None)
        if callable(update_header):
            info = chart.animations[animation]
            seconds = float(info.end_time) - float(info.start_time)
            badge = f"anim {animation} · {seconds if seconds > 0 else tracks.length:.2f}s"
            if getattr(self, "_foreign_rig", ""):
                badge += " · Boss/NPC rig"
            update_header(f"{self._combat_label} · {clip_name}", badge)
        playable_list = self.__dict__.get("_playable_move_list")
        playable_box = self.__dict__.get("_playable_chart_box")
        if (
            playable_list is not None
            and (
                playable_box is None
                or str(playable_box.currentData() or "").lower() == str(self._combat_path or "").lower()
            )
        ):
            from .window_moves_browser import _PLAYABLE_ANIM_ROLE

            playable_list.blockSignals(True)
            for row in range(playable_list.count()):
                item = playable_list.item(row)
                if item.data(_PLAYABLE_ANIM_ROLE) == int(animation):
                    playable_list.setCurrentItem(item)
                    break
            playable_list.blockSignals(False)
        self._check_duration_sync()

    def _refresh_combat_blend_timing(self, animation: Optional[int]) -> None:
        from cdmw.services.action_chart_timing import blend_window

        label = self.__dict__.get("_combat_blend_timing")
        if label is None:
            return
        chart = self._combat_chart
        window = (blend_window(chart, self._combat_data, animation)
                  if chart and animation is not None and 0 <= animation < len(chart.animations) else None)
        draft = self._motion_draft() if window else None
        held = draft.blend.get(window.path) if draft is not None else None
        label.set_window(window, getattr(self._services(), "read_file", None), held.edits if held else ())
        if "_blend_table" in self.__dict__:
            self._refresh_phase_durations(window)

    @staticmethod
    def _parse_speed_label(label: str) -> float:
        text = str(label or "").strip().lstrip("xX")
        try:
            value = float(text)
            return value if value > 0 else 1.0
        except ValueError:
            return 1.0

    def _sync_combat_speed_profile(self, *, matches_speed: Optional[bool] = None) -> bool:
        """Sync chart ActionSpeedRate, timeline speed windows, and Speed sliders into Playback."""

        playback = getattr(self, "_playback", None)
        entry = getattr(self, "_playback_entry", None)
        timeline = self.__dict__.get("_combat_timeline")
        tracks = timeline.tracks() if timeline is not None else None
        if playback is None or not playback.loaded or entry is None or tracks is None:
            return False
        track_clip = tracks.clip.replace("\\", "/").lower().lstrip("/")
        entry_path = entry.path.replace("\\", "/").lower()
        if not track_clip or not entry_path.endswith(track_clip):
            return False
        chart_rate = float(getattr(self._combat_chart, "action_speed_rate", 1.0) or 1.0)
        workspace = getattr(self, "_speed_workspace", None)
        whole_set = 1.0
        window_scale = 1.0
        if matches_speed is None:
            wanted = str(getattr(self, "_speed_preview_clip", "") or "").replace("\\", "/").lower()
            matches_speed = bool(wanted and entry_path.endswith(wanted.lstrip("/")))
        ws_set = ""
        if workspace is not None and hasattr(workspace, "state"):
            ws_set = str(workspace.state().get("set") or "").replace("\\", "/").strip("/").lower()
        combat_norm = str(getattr(self, "_combat_path", "") or "").replace("\\", "/").strip("/").lower()
        same_set = not ws_set or not combat_norm or ws_set == combat_norm
        if matches_speed and same_set and workspace is not None and hasattr(workspace, "set_factor_spin"):
            listed = hasattr(workspace, "scope") and workspace.scope() == "listed"
            whole_set = 1.0 if listed else max(0.05, float(workspace.set_factor_spin.value()))
            preview = max(0.05, float(getattr(self, "_speed_preview_factor", 1.0) or 1.0))
            window_scale = preview / whole_set
        elif matches_speed and same_set:
            window_scale = max(0.05, float(getattr(self, "_speed_preview_factor", 1.0) or 1.0))
        windows = tuple(
            (
                float(bar.begin),
                float(bar.end if bar.end is not None else bar.begin),
                max(0.05, self._parse_speed_label(bar.label) * window_scale),
            )
            for bar in tracks.track("speed")
        )
        playback.speed = whole_set
        playback.set_speed_profile(rate=chart_rate, windows=windows)
        return True

    def _prefetch_combat_sounds(self, tracks) -> None:
        """Decode SoundEvent bars on a worker so playback audio starts without UI stutter."""

        factory = getattr(self._services(), "audition", None)
        if tracks is None or not callable(factory):
            return
        missing_keys: list[int] = []
        for bar in tracks.bars:
            key = getattr(bar, "event_key", 0)
            if not (bar.is_sound and bar.kind_name != "KillSound" and key):
                continue
            key_int = int(key)
            if key_int in self._sound_wav_cache or key_int in self._sound_failed_keys:
                continue
            if key_int not in missing_keys:
                missing_keys.append(key_int)
        if not missing_keys:
            return
        batch = missing_keys[:8]
        task = getattr(self, "_sound_prefetch_task", None)
        if task is not None and getattr(task, "busy", False) and set(batch) <= self._sound_decoding:
            return
        self._sound_decoding = set(batch)
        jobs = [(key, factory(key)) for key in batch]

        def work(cancelled, _progress):
            decoded = []
            for key, job in jobs:
                if cancelled():
                    break
                try:
                    res = job()
                except Exception:  # noqa: BLE001 - optional preview audio never breaks combat view
                    res = None
                if cancelled():
                    break
                wav = getattr(res, "wav_path", None) if res is not None else None
                decoded.append((key, wav))
            return decoded

        self._run_combat_job(
            "_sound_prefetch_task",
            "combat_sound_prefetch",
            work,
            self._combat_sounds_prefetched,
        )

    def _combat_sounds_prefetched(self, result, _error) -> None:
        self._sound_decoding.clear()
        if not result:
            return
        from pathlib import Path

        for key, wav in result:
            key_int = int(key)
            if wav:
                self._sound_wav_cache[key_int] = Path(wav)
                self._sound_failed_keys.discard(key_int)
            else:
                self._sound_failed_keys.add(key_int)

    def _trigger_combat_sounds_in_window(self, prev_s: float, curr_s: float) -> None:
        timeline = self.__dict__.get("_combat_timeline")
        entry = getattr(self, "_playback_entry", None)
        tracks = timeline.tracks() if timeline is not None else None
        if tracks is None or entry is None:
            return
        track_clip = tracks.clip.replace("\\", "/").lower().lstrip("/")
        if not track_clip or not entry.path.replace("\\", "/").lower().endswith(track_clip):
            return
        wrapped = curr_s < prev_s
        if not wrapped and curr_s <= prev_s:
            return
        for bar in tracks.bars:
            if not bar.is_sound or bar.kind_name == "KillSound" or not bar.event_key:
                continue
            begin = max(0.0, float(bar.begin))
            hit = (begin > prev_s or begin <= curr_s) if wrapped else (prev_s < begin <= curr_s or (prev_s == 0.0 and begin == 0.0))
            if not hit:
                continue
            wav = self._sound_wav_cache.get(int(bar.event_key))
            if wav is not None:
                self._play_cached_wav(wav)

    def _dispose_sound_effect(self, effect) -> None:
        active = getattr(self, "_active_sound_effects", None)
        if isinstance(active, list) and effect in active:
            active.remove(effect)
        try:
            from shiboken6 import isValid
        except ImportError:
            def isValid(_obj) -> bool:
                return True
        if not isValid(effect):
            return
        try:
            effect.blockSignals(True)
            effect.stop()
            effect.deleteLater()
        except RuntimeError:
            pass

    def _stop_active_sound_effects(self) -> None:
        active = getattr(self, "_active_sound_effects", None)
        for effect in list(active or ()):
            self._dispose_sound_effect(effect)
        if isinstance(active, list):
            active.clear()

    def _play_cached_wav(self, wav_path) -> None:
        try:
            from pathlib import Path
            from PySide6.QtCore import QUrl
            from PySide6.QtMultimedia import QSoundEffect
        except ImportError:
            return
        path = Path(wav_path)
        if not path.is_file():
            return
        while len(self._active_sound_effects) >= _MAX_ACTIVE_SOUND_EFFECTS:
            self._dispose_sound_effect(self._active_sound_effects[0])
        effect = QSoundEffect(self)
        self._active_sound_effects.append(effect)

        def _cleanup_playing() -> None:
            try:
                if not effect.isPlaying():
                    self._dispose_sound_effect(effect)
            except RuntimeError:
                self._dispose_sound_effect(effect)

        def _cleanup_status() -> None:
            try:
                if effect.status() == QSoundEffect.Status.Error:
                    self._dispose_sound_effect(effect)
            except RuntimeError:
                self._dispose_sound_effect(effect)

        effect.playingChanged.connect(_cleanup_playing)
        effect.statusChanged.connect(_cleanup_status)
        effect.setVolume(0.75)
        effect.setSource(QUrl.fromLocalFile(str(path)))
        if effect not in self._active_sound_effects:
            return
        try:
            if effect.status() == QSoundEffect.Status.Error:
                self._dispose_sound_effect(effect)
                return
            effect.play()
        except RuntimeError:
            self._dispose_sound_effect(effect)

    # ── timeline ────────────────────────────────────────────────────

    def _on_combat_seek(self, seconds: float) -> None:
        from .playback import FPS

        playback = getattr(self, "_playback", None)
        if playback is None or not playback.loaded:
            self._combat_timeline.set_playhead(seconds)
            return
        playback.seek(seconds * FPS)
        slider = getattr(self, "_playback_slider", None)
        if slider is not None:
            slider.blockSignals(True)
            slider.setValue(int(playback.frame))
            slider.blockSignals(False)
        self._apply_playback_frame()

    def _sync_combat_playhead(self) -> None:
        timeline = self.__dict__.get("_combat_timeline")
        playback = getattr(self, "_playback", None)
        if timeline is None or playback is None or not playback.loaded:
            return
        timeline.set_playhead(playback.seconds)
        self._update_combat_overlay(sample=False)

    def _on_timeline_unit_changed(self, unit: str) -> None:
        self._combat_timeline.set_time_unit(unit)

    def _on_timeline_view_changed(self, zoom: float, scroll_s: float, unit: str) -> None:
        label = self.__dict__.get("_timeline_zoom_label")
        if label is not None:
            label.setText(f"{zoom:.1f}×")
        hscroll = self.__dict__.get("_timeline_hscroll")
        tracks = self._combat_timeline.tracks()
        if hscroll is not None:
            length = tracks.length if tracks is not None else 1.0
            max_scroll = max(0.0, length - self._combat_timeline.visible_span())
            steps = int(round(max_scroll * 1000))
            hscroll.blockSignals(True)
            hscroll.setVisible(not bool(getattr(self, "_timeline_collapsed", False)) and zoom > 1.01 and steps > 0)
            hscroll.setRange(0, steps)
            hscroll.setPageStep(max(1, int(round(self._combat_timeline.visible_span() * 1000))))
            hscroll.setValue(int(round(scroll_s * 1000)))
            hscroll.blockSignals(False)
        key_timeline = self._built_attr("_key_timeline")
        if key_timeline is not None:
            key_timeline.set_view(zoom, scroll_s, unit)

    def _on_timeline_hscroll(self, value: int) -> None:
        self._combat_timeline.set_scroll_seconds(value / 1000.0)

    def _populate_combat_add_menu(self) -> None:
        menu = self.__dict__.get("_combat_add_menu")
        if menu is None:
            return
        menu.clear()
        chart = getattr(self, "_combat_chart", None)
        data = getattr(self, "_combat_data", None)
        tracks = self._combat_timeline.tracks() if "_combat_timeline" in self.__dict__ else None
        if chart is None or data is None or tracks is None:
            empty = menu.addAction("Load a chart move first")
            empty.setEnabled(False)
            return
        templates = chart_insert_templates(chart, data, names=self._combat_names)
        if not templates:
            empty = menu.addAction("This chart has no template events or windows to copy")
            empty.setEnabled(False)
            return
        by_group = {"combat": [], "audio_fx": [], "other": []}
        for tpl in templates:
            by_group.setdefault(tpl.group, []).append(tpl)
        group_titles = (("combat", "Combat & Speed"), ("audio_fx", "Audio & FX"), ("other", "Other Events"))
        playback = getattr(self, "_playback", None)
        at_seconds = playback.seconds if (playback is not None and playback.loaded) else self._combat_timeline._playhead
        for gkey, gtitle in group_titles:
            items = by_group.get(gkey, [])
            if not items:
                continue
            sub = menu.addMenu(gtitle)
            for tpl in items:
                action = sub.addAction(tpl.label)
                action.triggered.connect(
                    lambda _checked=False, t=tpl, s=at_seconds, a=tracks.animation: self._insert_at_playhead(t, a, s)
                )

    def _insert_at_playhead(self, template, animation: int, at_seconds: float) -> None:
        self._queue_combat_edit(insert_edit(template, animation, at_seconds))

    def _queue_combat_edits(self, edits: tuple[dict, ...] | list[dict]) -> bool:
        if not edits:
            return False
        draft = self._motion_draft()
        if draft is None or not self._combat_path:
            self._combat_say("Combat edits need CDMW's game archives to be saved.")
            return False
        from cdmw.core.action_chart_binary import ActionChartError
        from cdmw.services.motion_mod_compose import draft_chart_view

        key = self._combat_path.replace("\\", "/").strip("/").lower()
        try:
            trial = draft.preview_combat_edits(self._combat_path, self._combat_label, edits)
            draft_chart_view(self._combat_shipped, self._combat_path, trial)
        except (ActionChartError, ValueError) as exc:
            self._combat_say(f"Not added: {exc}")
            return False
        try:
            draft.add_combat_edits(self._combat_path, self._combat_label, edits)
        except OSError as exc:
            self._combat_say(f"Not added: {exc}")
            return False
        self._combat_redo.pop(key, None)
        self._record_undo_context("combat")
        self._combat_timeline.follow(edits)
        self._rebuild_combat(self._combat_current_animation())
        self._combat_say("Added to Your mod. Save it there with your other changes.")
        return True

    def _record_undo_context(self, area: str) -> None:
        stack = getattr(self, "_undo_context_stack", None)
        if stack is None:
            stack = self._undo_context_stack = []
        if area in stack:
            stack.remove(area)
        stack.append(area)
        refresh = getattr(self, "_refresh_history_buttons", None)
        if callable(refresh):
            refresh()

    def _queue_combat_edit(self, edit: dict) -> bool:
        return self._queue_combat_edits((edit,))

    def _can_undo_combat(self) -> bool:
        draft = self._motion_draft()
        key = str(getattr(self, "_combat_path", "") or "").replace("\\", "/").strip("/").lower()
        entry = draft.combat.get(key) if (draft is not None and key) else None
        return bool(entry is not None and entry.edits)

    def _can_redo_combat(self) -> bool:
        key = str(getattr(self, "_combat_path", "") or "").replace("\\", "/").strip("/").lower()
        return bool(key and getattr(self, "_combat_redo", {}).get(key))

    def _undo_combat_edit(self) -> bool:
        draft = self._motion_draft()
        path = str(getattr(self, "_combat_path", "") or "")
        key = path.replace("\\", "/").strip("/").lower()
        popped = draft.peek_last_combat_batch(path) if (draft is not None and key) else ()
        if draft is None or not popped:
            return False
        try:
            if not draft.undo_combat_edit(path):
                return False
        except OSError as exc:
            self._combat_say(f"Not added: {exc}")
            return False
        self._combat_redo.setdefault(key, []).append(popped)
        self._rebuild_combat(self._combat_current_animation())
        self._combat_say("Undid timeline edit.")
        return True

    def _redo_combat_edit(self) -> bool:
        from cdmw.core.action_chart_binary import ActionChartError
        from cdmw.services.motion_mod_compose import draft_chart_view

        draft = self._motion_draft()
        path = str(getattr(self, "_combat_path", "") or "")
        key = path.replace("\\", "/").strip("/").lower()
        redo_stack = self._combat_redo.get(key) if key else None
        if draft is None or not path or not redo_stack:
            return False
        raw = redo_stack[-1]
        batch = raw if isinstance(raw, (list, tuple)) else (raw,)
        try:
            trial = draft.preview_combat_edits(path, self._combat_label or path, batch)
            if self._combat_shipped is not None:
                draft_chart_view(self._combat_shipped, path, trial)
        except (ActionChartError, ValueError) as exc:
            self._combat_say(f"Not added: {exc}")
            return False
        try:
            draft.add_combat_edits(path, self._combat_label or path, batch)
        except OSError as exc:
            self._combat_say(f"Not added: {exc}")
            return False
        redo_stack.pop()
        self._rebuild_combat(self._combat_current_animation())
        self._combat_say("Redid timeline edit.")
        return True

    def _duration_sync_context(self) -> Optional[tuple[object, float, float, tuple]]:
        chart = getattr(self, "_combat_chart", None)
        timeline = self.__dict__.get("_combat_timeline")
        tracks = timeline.tracks() if timeline is not None else None
        edit = getattr(self, "_clip_edit", None)
        if chart is None or tracks is None or edit is None or not tracks.clip:
            return None
        clip_rel = tracks.clip.replace("\\", "/").lower().lstrip("/")
        target = str(getattr(self, "_clip_edit_target", "") or "").replace("\\", "/").lower()
        entry = getattr(self, "_clip_edit_entry", None)
        entry_path = str(getattr(entry, "path", "") or "").replace("\\", "/").lower()
        if not ((target and target.endswith(clip_rel)) or (entry_path and entry_path.endswith(clip_rel))):
            return None
        anim_info = chart.animations[tracks.animation] if 0 <= tracks.animation < len(chart.animations) else None
        raw_end = float(getattr(anim_info, "end_time", 0.0) or 0.0) if anim_info is not None else 0.0
        anim_len = raw_end if raw_end > 0.0 else float(tracks.length or 0.0)
        clip_len = float(edit.duration or 0.0)
        if anim_len <= 0.0 or abs(clip_len - anim_len) <= 0.05:
            return None
        key = (str(getattr(self, "_combat_path", "")).lower(), int(tracks.animation), round(clip_len, 3))
        if key == getattr(self, "_duration_sync_dismissed", None):
            return None
        return tracks, anim_len, clip_len, key

    def _check_duration_sync(self) -> None:
        bar = self.__dict__.get("_duration_sync_bar")
        if bar is None:
            return
        ctx = self._duration_sync_context()
        if ctx is None:
            bar.setVisible(False)
            return
        _tracks, anim_len, clip_len, _key = ctx
        self._duration_sync_label.setText(
            f"Clip length ({clip_len:.2f} s) differs from chart move ({anim_len:.2f} s)."
        )
        bar.setVisible(True)

    def _dismiss_duration_sync(self) -> None:
        ctx = self._duration_sync_context()
        if ctx is not None:
            self._duration_sync_dismissed = ctx[3]
        bar = self.__dict__.get("_duration_sync_bar")
        if bar is not None:
            bar.setVisible(False)

    def _apply_duration_sync_end(self) -> None:
        timeline = self.__dict__.get("_combat_timeline")
        tracks = timeline.tracks() if timeline is not None else None
        edit = getattr(self, "_clip_edit", None)
        chart = getattr(self, "_combat_chart", None)
        if chart is None or tracks is None or edit is None:
            return
        anim_idx = int(tracks.animation)
        new_end = round(float(edit.duration), 4)
        self._queue_combat_edits([
            {"type": "value", "field": "animation.end_time", "value": new_end,
             "animation": anim_idx, "item": 0},
        ])

    def _apply_duration_sync_scale(self) -> None:
        timeline = self.__dict__.get("_combat_timeline")
        tracks = timeline.tracks() if timeline is not None else None
        edit = getattr(self, "_clip_edit", None)
        chart = getattr(self, "_combat_chart", None)
        if chart is None or tracks is None or edit is None:
            return
        anim_idx = int(tracks.animation)
        anim_info = chart.animations[anim_idx] if 0 <= anim_idx < len(chart.animations) else None
        raw_end = float(getattr(anim_info, "end_time", 0.0) or 0.0) if anim_info is not None else 0.0
        old_end = raw_end if raw_end > 0.0 else float(tracks.length or 0.0)
        new_end = round(float(edit.duration), 4)
        if old_end <= 1e-4:
            self._apply_duration_sync_end()
            return
        ratio = new_end / old_end
        from uuid import uuid4

        batch_id = f"sync-{uuid4().hex[:8]}"
        edits: list[dict] = []
        for bar in tracks.bars:
            if not bar.begin_field or bar.source == "branches":
                continue
            b_val = round(max(0.0, float(bar.begin) * ratio), 4)
            b_edit = {"type": "value", "field": bar.begin_field, "value": b_val,
                      "animation": anim_idx, "item": bar.item, "batch": batch_id}
            if bar.instant or not bar.end_field or bar.end is None:
                edits.append(b_edit)
                continue
            e_val = round(max(b_val, float(bar.end) * ratio), 4)
            e_edit = {"type": "value", "field": bar.end_field, "value": e_val,
                      "animation": anim_idx, "item": bar.item, "batch": batch_id}
            if b_val > bar.begin:
                edits.extend((e_edit, b_edit))
            else:
                edits.extend((b_edit, e_edit))
        edits.append({"type": "value", "field": "animation.end_time", "value": new_end,
                      "animation": anim_idx, "item": 0, "batch": batch_id})
        self._queue_combat_edits(edits)

    def _on_combat_retimed(self, bar, edit) -> None:
        self._queue_combat_edit(edit)

    def _on_combat_slid(self, bar, edits) -> None:
        self._queue_combat_edits(tuple(edits))

    # ── inspector (delegated to CombatInspectorMixin) ───────────────

    def _on_combat_bar_clicked(self, bar) -> None:
        self._show_combat_bar(bar)
        if bar is None:
            return
        anim_page = self._built_attr("_animation_page")
        switch = self.__dict__.get("_animation_switch")
        if anim_page is not None and self._lower.currentWidget() is anim_page and switch is not None:
            if switch.value() != "event":
                self._show_animation_page("event")

    def _combat_say(self, text: str) -> None:
        label = self.__dict__.get("_combat_status")
        if label is not None:
            label.setText(text)

    # ── overlays ────────────────────────────────────────────────────

    def _update_combat_overlay(self, *, sample: bool = True) -> None:
        viewport = getattr(self, "_viewport", None)
        tracks = self._combat_timeline.tracks() if "_combat_timeline" in self.__dict__ else None
        playback = getattr(self, "_playback", None)
        session = getattr(self, "_session", None)
        if viewport is None:
            return
        if tracks is None:
            self._combat_sweep = ()
            viewport.set_combat_overlay((), active=False, markers={}, label="", fx_events=())
            return
        entry = getattr(self, "_playback_entry", None)
        track_clip = tracks.clip.replace("\\", "/").lower().lstrip("/")
        same_clip = (entry is not None and playback is not None and playback.loaded
                     and bool(track_clip)
                     and entry.path.replace("\\", "/").lower().endswith(track_clip))
        now = playback.seconds if same_clip else -1.0
        attacks = tracks.track("attack")
        active = any(bar.begin <= now <= (bar.end if bar.end is not None else bar.begin + 1 / 30) for bar in attacks)
        if sample:
            self._combat_sweep = self._sample_sweep(attacks) if same_clip else ()
        markers = {}
        fx_events = []
        if session is not None and session.hierarchy is not None:
            fallback_point = None
            placed_hand = session.placed(SWEEP_SOCKET)
            if placed_hand is not None:
                fallback_point = placed_hand.world_position
            elif session.hierarchy.bones:
                fallback_point = session.hierarchy.bones[0].world_position
            for bar in tracks.bars:
                end_t = bar.end if bar.end is not None else bar.begin + 0.25
                if not (bar.begin <= now <= end_t):
                    continue
                first_point = None
                for name in bar.anchors:
                    placed = session.placed(name)
                    bone = session.hierarchy.by_name(name)
                    point = placed.world_position if placed is not None else (bone.world_position if bone else None)
                    if point is not None:
                        markers[name] = point
                        if first_point is None:
                            first_point = point
                if bar.track == "fx" and not bar.is_sound:
                    anchor_pt = first_point or fallback_point
                    if anchor_pt is not None:
                        progress = (now - bar.begin) / max(0.05, end_t - bar.begin)
                        fx_name = bar.label.split(": ", 1)[-1] if ": " in bar.label else bar.label
                        fx_events.append((anchor_pt, fx_name, progress))
        viewport.set_combat_overlay(getattr(self, "_combat_sweep", ()), active=active, markers=markers,
                                    label="attack window (the hand's path; no hit shape is decoded)",
                                    fx_events=tuple(fx_events))

    def _sample_sweep(self, attacks) -> tuple:
        """The hand socket's world positions across every attack window of the loaded clip."""

        from .playback import FPS

        session, playback = self._session, self._playback
        if session is None or not attacks or playback.clip is None or session.placed(SWEEP_SOCKET) is None:
            return ()
        points = []
        try:
            for bar in attacks:
                end = bar.end if bar.end is not None else bar.begin
                for step in range(SWEEP_SAMPLES + 1):
                    seconds = bar.begin + (end - bar.begin) * step / SWEEP_SAMPLES
                    session.apply_pose(playback.clip, seconds * FPS)
                    placed = session.placed(SWEEP_SOCKET)
                    if placed is not None:
                        points.append(placed.world_position)
        finally:
            session.apply_pose(playback.clip, playback.frame)
        return tuple(points)

    # ── All charts ──────────────────────────────────────────────────

    def _charts_page_shown(self) -> None:
        if self._catalog or self._catalog_task is not None:
            return
        factory = getattr(self._services(), "chart_catalog", None)
        if not callable(factory):
            self._charts_status.setText("All charts needs CDMW's game archives.")
            return
        job = factory()
        self._charts_status.setText("Reading every action chart (the first time takes a while)…")

        def work(cancelled, _p):
            if cancelled():
                return None
            return job(cancelled)

        self._run_combat_job("_catalog_task", "chart_catalog", work, self._catalog_ready)

    def _catalog_ready(self, result, error) -> None:
        sync = getattr(self, "_sync_loading_state", None)
        should_defer = getattr(self, "_should_defer_ui_work", None)
        if callable(should_defer) and should_defer():
            self._pending_catalog_result = (result, error)
            if callable(sync):
                sync()
            return
        if error or not result:
            if error:
                self._charts_status.setText(f"The charts could not be read: {error}")
            else:
                self._charts_status.setText("No action charts found in the current archives.")
            self._catalog_task = None
            if callable(sync):
                sync()
            return
        self._catalog = tuple(result)
        self._charts_list.clear()
        for entry in self._catalog:
            who = entry.playable or ("no skeleton" if not entry.has_skeleton else entry.skeleton.rsplit("/", 1)[-1])
            loaded_by = ", ".join(name for name in entry.characters if name != entry.playable)
            item = QListWidgetItem(f"{entry.label}  ·  {entry.group}  ·  {who}"
                                   + (f"  ·  also {loaded_by}" if loaded_by else ""))
            item.setData(_PATH_ROLE, entry.path)
            self._charts_list.addItem(item)
        resolved = sum(1 for entry in self._catalog if entry.has_skeleton)
        self._charts_status.setText(f"{len(self._catalog)} charts; {resolved} with a skeleton.")
        refresh_playable = getattr(self, "_refresh_playable_sets", None)
        if callable(refresh_playable):
            refresh_playable()
        pending = getattr(self, "_pending_chart", "")
        if pending:
            self.show_all_charts(pending)
        if callable(sync):
            sync()

    def _filter_charts(self, text: str) -> None:
        needle = text.strip().lower()
        for row in range(self._charts_list.count()):
            item = self._charts_list.item(row)
            item.setHidden(bool(needle) and needle not in item.text().lower())

    def _catalog_entry(self, path: str):
        return next((entry for entry in self._catalog if entry.path.lower() == str(path).lower()), None)

    def _open_catalog_item(self, item) -> None:
        if item is None:
            return
        entry = self._catalog_entry(item.data(_PATH_ROLE))
        if entry is None:
            return
        self._charts_play_button.setEnabled(entry.has_skeleton)
        self._charts_play_button.setToolTip("" if entry.has_skeleton else
                                            "No skeleton: this chart names no blend space with a skeleton and no clip "
                                            "folder with a matching .pab.")
        self.load_combat_chart(entry.path, label=entry.label)

    def _fill_chart_animations(self, chart, animation) -> None:
        box = self.__dict__.get("_charts_animation_box")
        if box is None:
            return
        box.blockSignals(True)
        box.clear()
        for info in chart.animations:
            box.addItem(f"{info.index}: {chart.clip_name(info).rsplit('/', 1)[-1]}", info.index)
        if animation is not None and animation >= 0:
            box.setCurrentIndex(max(0, box.findData(animation)))
        box.blockSignals(False)

    def _on_chart_animation_chosen(self, _index: int) -> None:
        animation = self._charts_animation_box.currentData()
        if animation is not None:
            self._show_combat_animation(int(animation))
            graph = getattr(self, "_combo_graph", None)
            if graph is not None:
                graph.select_animation(int(animation))
            if not self._viewport.isHidden() and self._combat_path:
                self._play_chart_path_in_3d(self._combat_path)

    def _on_combo_node(self, node) -> None:
        if node.animation_count:
            self._show_combat_animation(node.first_animation)
            box = self.__dict__.get("_charts_animation_box")
            if box is not None:
                box.blockSignals(True)
                box.setCurrentIndex(max(0, box.findData(node.first_animation)))
                box.blockSignals(False)

    def _on_combo_wire_selected(self, edge) -> None:
        if edge is None:
            return
        if edge.branches:
            branches_txt = ", ".join(f"#{b}{' (alt)' if sec else ''}" for b, sec in edge.branches)
            self._combat_say(
                f"Wire selected ({branches_txt}): drag its tip or output ● to another move to retarget."
            )
        else:
            self._combat_say("Selected wire uses an external or shared branch set.")

    def _on_branch_retarget_requested(self, source_node: int, branch_index: int, target_node: int) -> None:
        chart = getattr(self, "_combat_chart", None)
        data = getattr(self, "_combat_data", None)
        if chart is None or data is None:
            self._combat_say("Load a chart with archive access before rewiring branches.")
            return
        from cdmw.core.action_chart_binary import ActionChartError, LEAD_SKIPPED_KIND, decode_branch_graph
        from .combo_graph import friendly_node_label

        try:
            branch_graph = decode_branch_graph(chart, data)
        except ActionChartError as exc:
            self._combat_say(f"Cannot read chart branches: {exc}")
            return
        if not (0 <= source_node < len(chart.nodes) and 0 <= target_node < len(branch_graph.node_hashes)):
            return
        target_hash = int(branch_graph.node_hashes[target_node])
        if not target_hash:
            self._combat_say("Target move has no node hash in this chart.")
            return

        seen: set[tuple[int, bool]] = set()
        candidates: list[tuple[int, bool, int]] = []
        for lead in branch_graph.leads(source_node):
            if lead.branch < 0 or lead.reason == LEAD_SKIPPED_KIND:
                continue
            key = (int(lead.branch), bool(lead.second))
            if key in seen:
                continue
            seen.add(key)
            candidates.append((int(lead.branch), bool(lead.second), int(lead.target_node)))

        def _node_display(nidx: int) -> str:
            if nidx < 0:
                return "external/none"
            model = self._combo_graph.model() if getattr(self, "_combo_graph", None) is not None else None
            if model is not None:
                found = next((n for n in model.nodes if n.index == nidx), None)
                if found is not None:
                    return friendly_node_label(found.label)
            return f"Node {nidx}"

        def _commit(chosen_branch: int, is_second: bool) -> None:
            field = "branch.second_target_hash" if is_second else "branch.target_hash"
            anim = int(chart.nodes[source_node].first_animation)
            anim = max(0, min(anim, max(0, len(chart.animations) - 1)))
            edit = {
                "type": "value",
                "field": field,
                "value": int(target_hash),
                "animation": anim,
                "item": int(chosen_branch),
            }
            if self._queue_combat_edit(edit):
                graph = getattr(self, "_combo_graph", None)
                if graph is not None:
                    graph.select_node_index(source_node)
                self._combat_say(
                    f"Retargeted branch #{chosen_branch} to {_node_display(target_node)}. Added to Your mod."
                )

        if branch_index >= 0:
            graph = getattr(self, "_combo_graph", None)
            explicit_second = getattr(graph, "_pending_retarget_second", None) if graph is not None else None
            if explicit_second is not None:
                is_second = bool(explicit_second)
            else:
                matched = [c for c in candidates if c[0] == branch_index]
                is_second = matched[0][1] if len(matched) == 1 else False
            _commit(branch_index, is_second)
            return
        if not candidates:
            self._combat_say("No editable direct branch on this move (external or skipped branch).")
            return
        if len(candidates) == 1:
            _commit(candidates[0][0], candidates[0][1])
            return

        from PySide6.QtGui import QCursor
        from PySide6.QtWidgets import QMenu

        menu = QMenu(self)
        tgt_text = _node_display(target_node)
        for cand_branch, cand_second, cand_old_target in candidates:
            old_text = _node_display(cand_old_target)
            label = f"Branch #{cand_branch}{' (alt)' if cand_second else ''}: {old_text} → {tgt_text}"
            action = menu.addAction(label)
            action.triggered.connect(
                lambda _checked=False, b=cand_branch, sec=cand_second: _commit(b, sec)
            )
        menu.exec(QCursor.pos())

    def show_all_charts(self, path: str = "") -> None:
        """Moves & Animation > Moves > All charts, on ``path`` once the catalogue is read."""

        self._ensure_tab("animations")
        page = self._tab_page("animations")
        if page is not None:
            self._lower.setCurrentWidget(page)
        self._show_animation_page("charts")
        self._pending_chart = path
        if not path or not self._catalog:
            return
        filt = self.__dict__.get("_charts_filter")
        if filt is not None and filt.text():
            filt.clear()
        for row in range(self._charts_list.count()):
            item = self._charts_list.item(row)
            if str(item.data(_PATH_ROLE)).lower() == path.lower():
                self._pending_chart = ""
                already = self._charts_list.currentItem() is item
                self._charts_list.setCurrentItem(item)
                if already:
                    self._open_catalog_item(item)
                return
        self._pending_chart = ""
        self._charts_status.setText(f"{path} is not an editable action chart.")

    def _play_chart_animation(self) -> None:
        """Play the chosen animation: on the character for a playable chart, else on its own skeleton."""

        item = self._charts_list.currentItem()
        if item is None:
            return
        if self._viewport.isHidden():
            self.set_centre_view("viewport")
        path = str(item.data(_PATH_ROLE) or "")
        if path and path.lower() != str(getattr(self, "_combat_path", "") or "").lower():
            self._pending_autoplay_chart = path
            entry = self._catalog_entry(path)
            if self.load_combat_chart(path, label=entry.label if entry is not None else ""):
                return
            self._pending_autoplay_chart = ""
        self._play_chart_path_in_3d(path)

    def _play_chart_path_in_3d(self, path: str) -> None:
        """Play the currently selected timeline move of ``path`` in the 3D viewport."""

        entry = self._catalog_entry(path) if path else None
        tracks = self._combat_timeline.tracks()
        if entry is None or tracks is None or not entry.has_skeleton:
            return
        clip = tracks.clip
        if not clip:
            return
        if entry.playable:
            rig_task = getattr(self, "_rig_task", None)
            if rig_task is not None:
                rig_task.cancel()
            skel_norm = entry.skeleton.replace("\\", "/").lower()
            skel_parts = [part for part in skel_norm.split("/") if part]
            wanted_tail = skel_parts[-1] if skel_parts else ""

            def _matches_skel(model_key: str) -> bool:
                key = str(model_key or "").replace("\\", "/").lower().strip("/")
                if not key:
                    return False
                return key in skel_parts or key.rsplit("/", 1)[-1] == wanted_tail

            was_foreign = bool(self._foreign_rig)
            target_idx = -1
            if not _matches_skel(getattr(self._session, "model", "") or ""):
                for idx in range(self._model_box.count()):
                    if _matches_skel(self._model_box.itemData(idx)):
                        target_idx = idx
                        break
            if was_foreign or target_idx >= 0:
                self._pending_chart_play = (clip, 1.0)
                if was_foreign:
                    self._leave_foreign_rig()
                if target_idx >= 0 and target_idx != self._model_box.currentIndex():
                    self._model_box.setCurrentIndex(target_idx)
                if not getattr(self, "_model_loading", False) and getattr(self, "_pending_chart_play", None) is not None:
                    self._pending_chart_play = None
                    self._speed_preview_clip = clip
                    self._skip_combat_follow_once = True
                    self._on_speed_move_preview(clip, 1.0)
                return
            self._speed_preview_clip = clip
            self._skip_combat_follow_once = True
            self._on_speed_move_preview(clip, 1.0)
            return
        reader = getattr(self._services(), "read_file", None)
        if not callable(reader):
            return
        job = reader(entry.skeleton)
        self._charts_status.setText(f"Reading {entry.skeleton}…")

        def work(cancelled, _progress):
            data = job()
            return None if cancelled() or data is None else (entry, clip, data)

        self._run_combat_job("_rig_task", "chart_rig", work, self._foreign_rig_ready)

    def _foreign_rig_ready(self, result, error) -> None:
        if error or result is None:
            self._charts_status.setText(f"The skeleton could not be read: {error}" if error else "")
            return
        entry, clip, data = result
        from .resolver import resolver_from_baseline
        from .session import PlacementSession
        from .skeleton import BoneHierarchy

        try:
            hierarchy = BoneHierarchy.from_pab(data, entry.skeleton)
        except Exception as exc:  # noqa: BLE001 - a skeleton we cannot read is reported, never raised
            self._charts_status.setText(f"{entry.skeleton} could not be read: {exc}")
            return
        self._stop_playback()
        self._bindings = []
        invalidate_skinned = getattr(self, "_invalidate_skinned", None)
        if callable(invalidate_skinned):
            invalidate_skinned()
        else:
            self._skinned_meshes = []
            self._mesh_ready = self._mesh_body_ready = None
        self._body_mesh_cached = None
        self._session = PlacementSession(entry.skeleton.rsplit("/", 1)[-1], hierarchy,
                                         resolver_from_baseline(self._baseline), skeleton_path=entry.skeleton)
        stop_live = getattr(self, "_stop_live_mocap", None)
        if callable(stop_live):
            stop_live(hide_panel=False, restore_pose=False)
        self._live_mocap_scrub_solver = None
        self._live_mocap_retargeter = None
        self._live_mocap_sequence = None
        follow = getattr(self, "_editor_follow_character", None)
        if callable(follow):
            follow()
        self._foreign_rig = entry.skeleton
        if hasattr(self, "_show_bones") and not self._show_bones.isChecked():
            self._show_bones.setChecked(True)
        self._set_carry_visible(False)
        self._set_foreign_back_visible(True)
        self._refresh_scene()
        self._charts_status.setText(f"Skeleton-only: {entry.skeleton}. Carry & Fit is hidden for this rig.")
        self._speed_preview_clip = clip
        self._skip_combat_follow_once = True
        self._on_speed_move_preview(clip, 1.0)

    def _leave_foreign_rig(self) -> None:
        if not self._foreign_rig:
            return
        rig_task = getattr(self, "_rig_task", None)
        if rig_task is not None:
            rig_task.cancel()
        self._stop_playback()
        self._foreign_rig = ""
        self._set_carry_visible(True)
        self._set_foreign_back_visible(False)
        self._on_model_changed(self._model_box.currentIndex())

    def _set_foreign_back_visible(self, visible: bool) -> None:
        for attr in ("_charts_back_button", "_moves_foreign_back_button", "_header_foreign_back_button"):
            btn = self.__dict__.get(attr)
            if btn is not None:
                btn.setVisible(visible)

    def _set_carry_visible(self, visible: bool) -> None:
        page = getattr(self, "_carry_tab_page", None)
        index = self._lower.indexOf(page) if page is not None else -1
        if index >= 0:
            self._lower.setTabVisible(index, visible)
            if not visible and self._lower.currentIndex() == index:
                self._lower.setCurrentWidget(self._tab_page("animations"))


__all__ = ["MotionCombatMixin", "SWEEP_SOCKET"]
