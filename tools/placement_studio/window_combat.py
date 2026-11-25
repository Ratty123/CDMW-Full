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
    QButtonGroup,
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QRadioButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from .combat_timeline import CombatTimeline
from .combat_tracks import animation_tracks, field_edit
from .combo_graph import ComboGraph, graph_model

#: The hand socket whose path is drawn during attack windows.
SWEEP_SOCKET = "RHand_Socket"
SWEEP_SAMPLES = 12
_PATH_ROLE = Qt.ItemDataRole.UserRole + 7
#: Window arrays the Inspector can duplicate or delete records of (array -> structural key).
_WINDOW_KEYS = {"animationSpeedInfoArray": "speed", "justTimeFrameTagInfo": "parry", "defenceInfoArray": "defence"}
NO_MIRROR = ("Timing edits are not mirrored onto linked charts: they play the clip from other animations "
             "with their own timings. Speed factors can be mirrored on the Speed page.")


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

    # ── construction (called from the Moves & Speed builder) ────────

    def _build_combat_footer(self) -> QWidget:
        footer = QWidget()
        footer.setObjectName("combatFooter")
        row = QHBoxLayout(footer)
        row.setContentsMargins(0, 0, 0, 0)
        self._combat_timeline = CombatTimeline()
        self._combat_timeline.seek_requested.connect(self._on_combat_seek)
        self._combat_timeline.bar_selected.connect(self._show_combat_bar)
        self._combat_timeline.bar_retimed.connect(self._on_combat_retimed)
        self._combat_timeline.audition_requested.connect(self._audition_bar)
        row.addWidget(self._combat_timeline, 1)
        row.addWidget(self._build_combat_inspector())
        footer.setVisible(False)
        self._combat_footer = footer
        return footer

    def _build_combat_inspector(self) -> QWidget:
        panel = QWidget()
        panel.setObjectName("combatInspector")
        panel.setFixedWidth(300)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(4, 0, 0, 0)
        self._combat_title = QLabel("Select a bar")
        self._combat_title.setWordWrap(True)
        layout.addWidget(self._combat_title)
        self._combat_shared = QLabel("")
        self._combat_shared.setObjectName("HintLabel")
        self._combat_shared.setWordWrap(True)
        layout.addWidget(self._combat_shared)
        self._combat_form = QFormLayout()
        layout.addLayout(self._combat_form)
        self._combat_field_box = QComboBox()
        self._combat_field_box.setToolTip("A value of the event's payload; its meaning in game is not proven.")
        self._combat_value_edit = QLineEdit()
        self._combat_form.addRow("Field", self._combat_field_box)
        self._combat_form.addRow("Value", self._combat_value_edit)
        self._combat_field_box.currentIndexChanged.connect(self._on_combat_field_chosen)
        scope = QHBoxLayout()
        self._combat_only_this = QRadioButton("Only this move")
        self._combat_only_this.setChecked(True)
        self._combat_only_this.setToolTip("A shared event is copied for this move first, so other moves keep it.")
        self._combat_apply_all = QRadioButton("Apply to all")
        group = QButtonGroup(panel)
        group.addButton(self._combat_only_this)
        group.addButton(self._combat_apply_all)
        scope.addWidget(self._combat_only_this)
        scope.addWidget(self._combat_apply_all)
        layout.addLayout(scope)
        buttons = QHBoxLayout()
        self._combat_apply_button = QPushButton("Add to Your mod")
        self._combat_apply_button.clicked.connect(self._apply_combat_field)
        self._combat_play_button = QPushButton("Play")
        self._combat_play_button.setToolTip("Play the sound this event starts (the first one it reaches).")
        self._combat_play_button.clicked.connect(lambda: self._audition_bar(self._combat_timeline.selected()))
        buttons.addWidget(self._combat_apply_button)
        buttons.addWidget(self._combat_play_button)
        layout.addLayout(buttons)
        structure = QHBoxLayout()
        self._combat_duplicate_button = QPushButton("Duplicate")
        self._combat_duplicate_button.setToolTip("Add a copy of this event or window to the move (a structural edit).")
        self._combat_duplicate_button.clicked.connect(lambda: self._structure_selected("duplicate"))
        self._combat_delete_button = QPushButton("Delete")
        self._combat_delete_button.setToolTip("Take this event or window out of the move (a structural edit).")
        self._combat_delete_button.clicked.connect(lambda: self._structure_selected("delete"))
        structure.addWidget(self._combat_duplicate_button)
        structure.addWidget(self._combat_delete_button)
        layout.addLayout(structure)
        self._combat_mirror = QLabel(NO_MIRROR)
        self._combat_mirror.setObjectName("HintLabel")
        self._combat_mirror.setWordWrap(True)
        layout.addWidget(self._combat_mirror)
        self._combat_status = QLabel("")
        self._combat_status.setObjectName("HintLabel")
        self._combat_status.setWordWrap(True)
        layout.addWidget(self._combat_status)
        self._audition_panel = None
        layout.addStretch(1)
        self._show_combat_bar(None)
        return panel

    def _build_charts_page(self) -> QWidget:
        """Moves & Speed > All charts: every action chart, bosses and NPCs included."""

        page = QWidget()
        page.setObjectName("allChartsPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(8, 8, 8, 8)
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
        layout.addWidget(self._charts_animation_box)
        row = QHBoxLayout()
        self._charts_play_button = QPushButton("Play in 3D")
        self._charts_play_button.clicked.connect(self._play_chart_animation)
        self._charts_back_button = QPushButton("Back to the character")
        self._charts_back_button.clicked.connect(self._leave_foreign_rig)
        self._charts_back_button.setVisible(False)
        row.addWidget(self._charts_play_button)
        row.addWidget(self._charts_back_button)
        row.addStretch(1)
        layout.addLayout(row)
        self._charts_status = QLabel("")
        self._charts_status.setObjectName("HintLabel")
        self._charts_status.setWordWrap(True)
        layout.addWidget(self._charts_status)
        return page

    def _build_centre_view(self, viewport: QWidget) -> QWidget:
        """The 3D view and the Combo Graph side by side; the view toolbar's switch shows one or both."""

        self._combo_graph = ComboGraph()
        self._combo_graph.node_selected.connect(self._on_combo_node)
        self._centre_splitter = QSplitter(Qt.Horizontal)
        self._centre_splitter.addWidget(viewport)
        self._centre_splitter.addWidget(self._combo_graph)
        self._centre_splitter.setChildrenCollapsible(False)
        self._combo_graph.setVisible(False)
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
        graph = getattr(self, "_combo_graph", None)
        if graph is None:
            return
        self._viewport.setVisible(mode in ("viewport", "split"))
        graph.setVisible(mode in ("graph", "split"))
        switch = getattr(self, "_centre_switch", None)
        if switch is not None and switch.value() != mode:
            switch.set_value(mode)

    # ── footer visibility ───────────────────────────────────────────

    def _combat_footer_wanted(self) -> bool:
        from .layout_util import is_current_page

        stack = self._built_attr("_animation_stack")
        page = self._built_attr("_animation_page")
        return (stack is not None and page is not None and stack.currentIndex() in (3, 4)
                and is_current_page(page) and self._lower.currentWidget() is page)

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
        if error or result is None:
            self._combat_say(f"The chart could not be read: {error}" if error else "The game holds no such chart.")
            return
        path, label, data, names, clip, animation = result
        self._combat_path, self._combat_label, self._combat_names = path, label, names
        self._combat_shipped = data
        self._combat_clip = clip
        self._rebuild_combat(animation)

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
        fill_blends = getattr(self, "_fill_blend_choices", None)
        if fill_blends is not None:
            fill_blends()

    def _combat_current_animation(self) -> int:
        tracks = self._combat_timeline.tracks() if hasattr(self, "_combat_timeline") else None
        if tracks is not None and self._combat_chart is not None and tracks.animation < len(self._combat_chart.animations):
            return tracks.animation
        return 0

    def _show_combat_animation(self, animation: Optional[int]) -> None:
        chart, data = self._combat_chart, self._combat_data
        if chart is None or animation is None or not 0 <= animation < len(chart.animations):
            self._combat_timeline.set_tracks(None)
            return
        tracks = animation_tracks(chart, data, animation, names=self._combat_names)
        self._combat_timeline.set_tracks(tracks)
        others = len(self._combat_animations) - 1
        self._combat_say(f"{self._combat_label}: animation {animation} ({tracks.clip.rsplit('/', 1)[-1]})"
                         + (f"; {others} other animation(s) of this chart play this move" if others > 0 else "")
                         + "".join(". " + note for note in tracks.notes[:1]))
        self._update_combat_overlay()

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

    def _queue_combat_edit(self, edit: dict) -> bool:
        draft = self._motion_draft()
        if draft is None or not self._combat_path:
            self._combat_say("Combat edits need CDMW's game archives to be saved.")
            return False
        from cdmw.core.action_chart_binary import ActionChartError
        from cdmw.services.motion_mod_compose import draft_chart_view
        from cdmw.services.motion_mod_draft import CombatDraftEntry

        key = self._combat_path.replace("\\", "/").strip("/").lower()
        held = draft.combat.get(key)
        trial = CombatDraftEntry(self._combat_path, self._combat_label, (held.edits if held else ()) + (edit,))
        try:
            draft_chart_view(self._combat_shipped, self._combat_path, trial)  # refuse it now, not on save
        except (ActionChartError, ValueError) as exc:
            self._combat_say(f"Not added: {exc}")
            return False
        draft.add_combat_edit(self._combat_path, self._combat_label, edit)
        self._rebuild_combat(self._combat_current_animation())
        self._combat_say("Added to Your mod. Save it there with your other changes.")
        return True

    def _on_combat_retimed(self, bar, edit) -> None:
        self._queue_combat_edit(edit)

    # ── inspector ───────────────────────────────────────────────────

    def _show_combat_bar(self, bar) -> None:
        self._combat_field_box.blockSignals(True)
        self._combat_field_box.clear()
        if bar is None:
            self._combat_title.setText("Select a bar to see its fields.")
            self._combat_shared.setText("")
        else:
            end = "instant" if bar.end is None else f"{bar.end:.3f} s"
            self._combat_title.setText(f"{bar.kind_name or bar.source}: {bar.label}\n{bar.begin:.3f} s → {end}")
            users = len(bar.shared_by)
            self._combat_shared.setText(f"Shared by {users} moves: Only this move copies it first." if users > 1
                                        else "")
            self._combat_apply_all.setText(f"Apply to all ({users})" if users > 1 else "Apply to all")
            for name, value in bar.fields:
                self._combat_field_box.addItem(name, value)
        self._combat_field_box.blockSignals(False)
        editable = bar is not None and bool(bar.fields)
        for widget in (self._combat_field_box, self._combat_value_edit, self._combat_apply_button,
                       self._combat_only_this, self._combat_apply_all):
            widget.setEnabled(editable)
        self._combat_play_button.setEnabled(bar is not None and bar.is_sound and bool(bar.event_key)
                                            and callable(getattr(self._services(), "audition", None)))
        structural = bar is not None and (bar.source == "event" or bar.source in _WINDOW_KEYS)
        self._combat_duplicate_button.setEnabled(structural)
        self._combat_delete_button.setEnabled(structural)
        self._on_combat_field_chosen()

    def _on_combat_field_chosen(self, _index: int = 0) -> None:
        value = self._combat_field_box.currentData()
        self._combat_value_edit.setText("" if value is None else (f"{value:.6g}" if isinstance(value, float)
                                                                   else str(value)))

    def _apply_combat_field(self) -> None:
        bar = self._combat_timeline.selected()
        name = self._combat_field_box.currentText()
        old = self._combat_field_box.currentData()
        if bar is None or not name:
            return
        text = self._combat_value_edit.text().strip()
        try:
            value = float(text) if isinstance(old, float) else int(text, 0)
        except ValueError:
            self._combat_say(f"{text!r} is not a number.")
            return
        try:
            edit = field_edit(bar, name, value, apply_to_all=self._combat_apply_all.isChecked())
        except ValueError as exc:
            self._combat_say(str(exc))
            return
        self._queue_combat_edit(edit)

    def _structure_selected(self, action: str) -> None:
        """Queue a Tier B edit for the selected bar: duplicate or delete its event or window."""

        bar = self._combat_timeline.selected()
        if bar is None:
            return
        if bar.source == "event":
            edit = {"type": "structure", "op": f"{action}_event", "animation": bar.animation, "item": bar.item}
        elif bar.source in _WINDOW_KEYS:
            edit = {"type": "structure", "op": f"{action}_window", "animation": bar.animation, "item": bar.item,
                    "window": _WINDOW_KEYS[bar.source]}
        else:
            self._combat_say("Only frame events and speed, parry and defence windows can be added or removed.")
            return
        self._queue_combat_edit(edit)

    def _combat_say(self, text: str) -> None:
        label = self.__dict__.get("_combat_status")
        if label is not None:
            label.setText(text)

    # ── audition ────────────────────────────────────────────────────

    def _audition_bar(self, bar) -> None:
        factory = getattr(self._services(), "audition", None)
        if bar is None or not bar.is_sound:
            return
        if not callable(factory):
            self._combat_say("Playing sounds needs CDMW's game archives.")
            return
        if not bar.event_key:
            self._combat_say("This sound event names no Wwise event (a voice switch plays per speaker).")
            return
        job = factory(bar.event_key)
        self._combat_say(f"Decoding {bar.label}…")

        def work(cancelled, _progress):
            return None if cancelled() else job()

        self._run_combat_job("_audition_task", "combat_audition", work, self._audition_ready)

    def _audition_ready(self, result, error) -> None:
        if error or result is None:
            self._combat_say(f"Cannot play it: {error}" if error else "")
            return
        panel = self._audition_panel
        if panel is None:
            from cdmw.ui.audio_studio.audition import AuditionPanel

            panel = self._audition_panel = AuditionPanel()
            self._combat_inspector_layout().insertWidget(self._combat_inspector_layout().count() - 1, panel)
        panel.show_result(result, autoplay=True)
        self._combat_say(f"Playing {result.source_path}.")

    def _combat_inspector_layout(self):
        return self.findChild(QWidget, "combatInspector").layout()

    # ── overlays ────────────────────────────────────────────────────

    def _update_combat_overlay(self, *, sample: bool = True) -> None:
        viewport = getattr(self, "_viewport", None)
        tracks = self._combat_timeline.tracks() if "_combat_timeline" in self.__dict__ else None
        playback = getattr(self, "_playback", None)
        session = getattr(self, "_session", None)
        if viewport is None or tracks is None:
            return
        entry = getattr(self, "_playback_entry", None)
        same_clip = (entry is not None and playback is not None and playback.loaded
                     and entry.path.replace("\\", "/").lower().endswith(tracks.clip.replace("\\", "/").lower().lstrip("/")))
        now = playback.seconds if same_clip else -1.0
        attacks = tracks.track("attack")
        active = any(bar.begin <= now <= (bar.end if bar.end is not None else bar.begin + 1 / 30) for bar in attacks)
        if sample:
            self._combat_sweep = self._sample_sweep(attacks) if same_clip else ()
        markers = {}
        if session is not None and session.hierarchy is not None:
            for bar in tracks.bars:
                if not bar.anchors or not (bar.begin <= now <= (bar.end if bar.end is not None else bar.begin + 0.2)):
                    continue
                for name in bar.anchors:
                    placed = session.placed(name)
                    bone = session.hierarchy.by_name(name)
                    point = placed.world_position if placed is not None else (bone.world_position if bone else None)
                    if point is not None:
                        markers[name] = point
        viewport.set_combat_overlay(getattr(self, "_combat_sweep", ()), active=active, markers=markers,
                                    label="attack window (the hand's path; no hit shape is decoded)")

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
        self._run_combat_job("_catalog_task", "chart_catalog", lambda cancelled, _p: None if cancelled() else job(),
                             self._catalog_ready)

    def _catalog_ready(self, result, error) -> None:
        if error or result is None:
            self._charts_status.setText(f"The charts could not be read: {error}" if error else "")
            self._catalog_task = None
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
        pending = getattr(self, "_pending_chart", "")
        if pending:
            self.show_all_charts(pending)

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

    def _on_combo_node(self, node) -> None:
        if node.animation_count:
            self._show_combat_animation(node.first_animation)
            box = self.__dict__.get("_charts_animation_box")
            if box is not None:
                box.blockSignals(True)
                box.setCurrentIndex(max(0, box.findData(node.first_animation)))
                box.blockSignals(False)

    def show_all_charts(self, path: str = "") -> None:
        """Moves & Speed > All charts, on ``path`` once the catalogue is read (Browse Archives' entry point)."""

        self._ensure_tab("animations")
        page = self._tab_page("animations")
        if page is not None:
            self._lower.setCurrentWidget(page)
        self._show_animation_page("charts")
        self._pending_chart = path
        if not path or not self._catalog:
            return
        for row in range(self._charts_list.count()):
            item = self._charts_list.item(row)
            if str(item.data(_PATH_ROLE)).lower() == path.lower():
                self._pending_chart = ""
                self._charts_list.setCurrentItem(item)
                return
        self._pending_chart = ""
        self._charts_status.setText(f"{path} is not an editable action chart.")

    def _play_chart_animation(self) -> None:
        """Play the chosen animation: on the character for a playable chart, else on its own skeleton."""

        item = self._charts_list.currentItem()
        entry = self._catalog_entry(item.data(_PATH_ROLE)) if item is not None else None
        tracks = self._combat_timeline.tracks()
        if entry is None or tracks is None or not entry.has_skeleton:
            return
        clip = tracks.clip
        if entry.playable:
            self._leave_foreign_rig()
            self._speed_preview_clip = clip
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
        self._session = PlacementSession(entry.skeleton.rsplit("/", 1)[-1], hierarchy,
                                         resolver_from_baseline(self._baseline), skeleton_path=entry.skeleton)
        self._foreign_rig = entry.skeleton
        self._set_carry_visible(False)
        self._charts_back_button.setVisible(True)
        self._refresh_scene()
        self._charts_status.setText(f"Skeleton-only: {entry.skeleton}. Carry & Fit is hidden for this rig.")
        self._speed_preview_clip = clip
        self._on_speed_move_preview(clip, 1.0)

    def _leave_foreign_rig(self) -> None:
        if not self._foreign_rig:
            return
        self._foreign_rig = ""
        self._set_carry_visible(True)
        self._charts_back_button.setVisible(False)
        self._on_model_changed(self._model_box.currentIndex())

    def _set_carry_visible(self, visible: bool) -> None:
        page = getattr(self, "_carry_tab_page", None)
        index = self._lower.indexOf(page) if page is not None else -1
        if index >= 0:
            self._lower.setTabVisible(index, visible)
            if not visible and self._lower.currentIndex() == index:
                self._lower.setCurrentWidget(self._tab_page("animations"))


__all__ = ["MotionCombatMixin", "NO_MIRROR", "SWEEP_SOCKET"]
