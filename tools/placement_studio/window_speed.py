"""Moves & Speed > Speed: Animation speed inside Motion & Combat, playing the chosen move in 3D.

The page itself is CDMW's Animation speed page (`cdmw.ui.speed_prefabs.workspace`), handed in
through `MotionServices.speed_page` the first time this page opens, so opening Motion &
Combat reads no action chart until Speed is shown. Choosing a move plays its clip in the view
at the factor it would get; changing a factor changes the playback rate at once. "Add to Your
mod" queues the set in the shared Motion & Combat draft, which Your mod lists and saves
with every other change.
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

#: The speed page's clips are relative to this folder.
_MOTION_ROOT = "character/motion/"


class MovesSpeedMixin:
    """Mixed into `PlacementStudioWindow`."""

    def _init_speed_state(self) -> None:
        self._speed_workspace = None
        self._speed_preview_factor = 1.0
        self._speed_preview_clip = ""
        self._draft_unsubscribe = None
        self._chart_reader_warm = False
        draft = self._motion_draft()
        if draft is not None:
            self._draft_unsubscribe = draft.subscribe(self._on_motion_draft_changed)
            if not draft.empty:
                from PySide6.QtCore import QTimer

                QTimer.singleShot(0, self._warm_chart_reader)  # a draft restored after a restart

    def _motion_draft(self):
        services = getattr(self, "_motion_services", None)
        factory = getattr(services, "draft", None)
        if not callable(factory):
            return None
        try:
            return factory()
        except Exception:  # noqa: BLE001 - a draft that cannot be opened leaves Your mod without speed
            return None

    def _on_motion_draft_changed(self) -> None:
        refresh = getattr(self, "_refresh_mod_list", None)
        if callable(refresh):
            refresh()
        workspace = getattr(self, "_speed_workspace", None)
        if workspace is not None and hasattr(workspace, "refresh_queue_state"):
            workspace.refresh_queue_state()
        built = getattr(self, "_built_attr", None)
        blend_path = built("_blend_path", "") if callable(built) else getattr(self, "_blend_path", "")
        blend_data = built("_blend_data", None) if callable(built) else getattr(self, "_blend_data", None)
        blend_rows = built("_blend_rows", None) if callable(built) else getattr(self, "_blend_rows", None)
        blend_table = built("_blend_table", None) if callable(built) else getattr(self, "_blend_table", None)
        populate = getattr(self, "_populate_blend_table", None)
        if (
            blend_path
            and blend_data is not None
            and blend_rows is not None
            and callable(populate)
            and (blend_table is None or not blend_table.hasFocus())
        ):
            populate(blend_path, blend_data, blend_rows)
        if "_combat_blend_timing" in self.__dict__:
            self._refresh_combat_blend_timing(self._combat_current_animation())
        self._warm_chart_reader()

    def _warm_chart_reader(self) -> None:
        """Read the chart index on a worker once there is something to save, so saving does not wait on it."""

        services = getattr(self, "_motion_services", None)
        job_factory = getattr(services, "chart_reader_job", None)
        reader = getattr(services, "chart_reader", None)
        draft = self._motion_draft()
        if self._chart_reader_warm or (not callable(job_factory) and not callable(reader)) or draft is None or draft.empty:
            return
        self._chart_reader_warm = True
        job = job_factory() if callable(job_factory) else reader
        from .background import LatestTask

        task = getattr(self, "_chart_reader_task", None)
        if task is None:
            task = self._chart_reader_task = LatestTask(self)
            task.setObjectName("motion_chart_index")

        def work(cancelled, _progress):
            if cancelled():
                return None
            try:
                job()  # the index is cached per game state; the save reuses it
            except (OSError, ValueError):
                return None
            return True

        task.submit(work)

    def _build_speed_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("movesSpeedPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        self._speed_host_layout = layout
        self._speed_note = QLabel(
            "Animation speed needs CDMW's game archives. Open Motion & Combat in CDMW to change how "
            "fast moves play.")
        self._speed_note.setObjectName("HintLabel")
        self._speed_note.setWordWrap(True)
        layout.addWidget(self._speed_note)
        layout.addStretch(1)
        self._speed_page = page
        return page

    def _attach_speed_page(self) -> None:
        """Put the Animation speed page here the first time Speed is shown."""

        if self._speed_workspace is not None:
            return
        services = getattr(self, "_motion_services", None)
        provider = getattr(services, "speed_page", None)
        if not callable(provider):
            return
        found = provider()
        if not found:
            return
        workspace, page = found
        self._speed_workspace = workspace
        layout = self._speed_host_layout
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        layout.addWidget(page, 1)
        page.show()
        self._speed_sounds = QLabel("")
        self._speed_sounds.setObjectName("HintLabel")
        self._speed_sounds.setWordWrap(True)
        self._speed_sounds.setToolTip("The move's sound events, named from the game's .pasound files.")
        layout.addWidget(self._speed_sounds)
        signal = getattr(workspace, "move_preview_requested", None)
        if signal is not None:
            signal.connect(self._on_speed_move_preview)

    def _speed_page_shown(self) -> None:
        self._attach_speed_page()
        workspace = self._speed_workspace
        if workspace is None or not hasattr(workspace, "page_shown"):
            return
        workspace.page_shown("animation")
        # The page opens on the moveset that is open here, once per moveset: after that the
        # user's own choice on the page stays.
        path = str(getattr(self, "_combat_path", "") or "")
        if path and path != getattr(self, "_speed_opened_for", ""):
            self._speed_opened_for = path
            offer = getattr(workspace, "offer_set", None)
            if callable(offer):
                offer(path)

    def show_speed_page(self) -> None:
        """Open Moves & Speed > Speed (the shell's route for the Animation speed page)."""

        self._ensure_tab("animations")
        page = self._tab_page("animations")
        if page is not None:
            self._lower.setCurrentWidget(page)
        self._show_animation_page("speed")

    # ── the move in 3D ──────────────────────────────────────────────

    def _on_speed_move_preview(self, clip: str, factor: float) -> None:
        """Play the chosen move at its factor; a factor change on the same move only re-times it."""

        self._speed_preview_factor = float(factor) if factor > 0 else 1.0
        playback = getattr(self, "_playback", None)
        follow_chart = not getattr(self, "_skip_combat_follow_once", False)
        self._skip_combat_follow_once = False
        if not clip:
            return
        current = getattr(self, "_playback_entry", None)
        wanted = clip.replace("\\", "/").lower()
        self._speed_preview_clip = clip
        workspace = getattr(self, "_speed_workspace", None)
        state = workspace.state() if workspace is not None and hasattr(workspace, "state") else {}
        ws_set = str(state.get("set") or "").replace("\\", "/").strip("/").lower()
        combat_path = str(getattr(self, "_combat_path", "") or "").replace("\\", "/").strip("/").lower()
        built = getattr(self, "_built_attr", None)
        timeline = built("_combat_timeline") if callable(built) else getattr(self, "_combat_timeline", None)
        tracks = timeline.tracks() if timeline is not None else None
        services = getattr(self, "_motion_services", None)
        can_read_chart = callable(getattr(services, "read_file", None))
        same_timeline = (
            not ws_set
            or not can_read_chart
            or (
                ws_set == combat_path
                and tracks is not None
                and bool(tracks.clip)
                and _same_clip(tracks.clip, wanted)
            )
        )
        same_loaded_clip = (
            current is not None
            and _same_clip(current.path, wanted)
            and playback is not None
            and playback.loaded
        )
        if same_loaded_clip and (not follow_chart or same_timeline):
            self._apply_speed_preview_rate()
            if not follow_chart and not playback.playing and playback.last_frame > 0:
                self._playback_loop_box.setChecked(True)
                self._on_playback_toggle()
            return
        self._request_move_sounds(clip)
        follow = getattr(self, "_combat_follow_move", None)
        if follow_chart and follow is not None:
            follow(clip)
        if same_loaded_clip:
            self._apply_speed_preview_rate()
            return

        def play() -> None:
            if self._speed_preview_clip != clip:
                return  # a later move was chosen meanwhile
            index = getattr(self, "_clip_index", None)
            entry = None
            if index is not None:
                entry = index.find(clip) or index.find(_MOTION_ROOT + clip.lstrip("/"))
            if entry is None:
                self.statusBar().showMessage(f"{clip} is not in the clip index, so it cannot be played here.")
                return
            self._play_clip_entry(entry, autoplay=True)

        self._when_clips_ready("speed_preview", play)

    def _request_move_sounds(self, clip: str) -> None:
        """List the move's sound events under the page; read on a worker, the latest move wins."""

        services = getattr(self, "_motion_services", None)
        factory = getattr(services, "sound_cues", None)
        label = getattr(self, "_speed_sounds", None)
        workspace = self._speed_workspace
        state = workspace.state() if workspace is not None and hasattr(workspace, "state") else {}
        chart = str(state.get("set") or "")
        if not callable(factory) or label is None or not chart:
            return
        if getattr(self, "_sound_task", None) is None:
            from .background import LatestTask

            self._sound_task = LatestTask(self)
            self._sound_task.setObjectName("move_sound_names")
            self._sound_task.ready.connect(self._move_sounds_ready)
        job = factory(chart, clip)
        label.setText("Reading the move's sound events…")
        self._sound_task.submit(lambda cancelled, _progress: None if cancelled() else (clip, job()))

    def _move_sounds_ready(self, result, error) -> None:
        label = getattr(self, "_speed_sounds", None)
        if label is None:
            return
        if error or result is None:
            label.setText(f"Sound events could not be read: {error}" if error else "")
            return
        clip, cues = result
        if clip != self._speed_preview_clip and self._speed_preview_clip:
            return  # an older move's answer
        if not cues:
            label.setText("No sound events in this move.")
            return
        names = list(dict.fromkeys(f"{cue.label} ({cue.begin:.2f} s)" for cue in cues))
        label.setText("Sounds: " + ", ".join(names[:8]) + (f" and {len(names) - 8} more" if len(names) > 8 else ""))

    def _show_speed_rate(self) -> None:
        playback = getattr(self, "_playback", None)
        if playback is None or not playback.loaded:
            return
        if playback.speed_windows:
            eff = playback.effective_speed_at(playback.seconds)
            self.statusBar().showMessage(
                f"Playing {playback.label} at {eff:g}x (chart rate + speed windows).")
        else:
            self.statusBar().showMessage(
                f"Playing {playback.label} at {playback.speed:g}x (the game applies a move's factor inside its "
                "speed windows only).")

    def _apply_speed_preview_rate(self) -> None:
        """Called after a clip loads or Speed factors change: sync playback speed and chart speed windows."""

        playback = getattr(self, "_playback", None)
        entry = getattr(self, "_playback_entry", None)
        if playback is None:
            return
        wanted = self._speed_preview_clip.replace("\\", "/").lower()
        matches_speed = bool(wanted and entry is not None and _same_clip(entry.path, wanted))
        sync_profile = getattr(self, "_sync_combat_speed_profile", None)
        if callable(sync_profile) and sync_profile(matches_speed=matches_speed):
            self._show_speed_rate()
            return
        if matches_speed:
            playback.speed = self._speed_preview_factor
            playback.set_speed_profile(rate=1.0, windows=())
            self._show_speed_rate()
        else:
            playback.speed = 1.0
            playback.set_speed_profile(rate=1.0, windows=())

    # ── Your mod ────────────────────────────────────────────────────

    def _speed_entries(self) -> tuple:
        draft = self._motion_draft()
        return draft.speed_entries() if draft is not None else ()

    def _combat_entries(self) -> tuple:
        draft = self._motion_draft()
        return draft.combat_entries() if draft is not None else ()

    def _speed_summary_groups(self) -> list:
        """Your mod's lines for the draft: animation speed, then combat edits (no chart is read)."""

        from cdmw.services.motion_mod_compose import combat_group_summary, speed_group_summary

        groups = []
        if self._speed_entries():
            groups.append(speed_group_summary(self._speed_entries()))
        if self._combat_entries():
            groups.append(combat_group_summary(self._combat_entries()))
        draft = self._motion_draft()
        if draft is not None and draft.blend:
            from cdmw.services.motion_mod_compose import blend_group_summary

            groups.append(blend_group_summary(draft.blend_entries()))
        return groups

    def _speed_save_groups(self, include) -> list:
        """The draft's groups with their chart transforms; reads the shipped charts (on save only)."""

        from cdmw.services.motion_mod_compose import (COMBAT_GROUP_KEY, SPEED_GROUP_KEY, combat_edit_group,
                                                      speed_edit_group)

        from cdmw.services.motion_mod_compose import BLEND_GROUP_KEY, blend_edit_group

        draft = self._motion_draft()
        wanted = [(SPEED_GROUP_KEY, self._speed_entries(), speed_edit_group),
                  (COMBAT_GROUP_KEY, self._combat_entries(), combat_edit_group),
                  (BLEND_GROUP_KEY, draft.blend_entries() if draft is not None else (), blend_edit_group)]
        wanted = [item for item in wanted if item[1] and item[0] in include]
        if not wanted:
            return []
        services = getattr(self, "_motion_services", None)
        reader = getattr(services, "chart_reader", None)
        if not callable(reader):
            raise ValueError("Animation speed and combat changes need CDMW's game archives to be saved.")
        read = reader()
        groups = [build(entries, read) for _key, entries, build in wanted]
        return [group for group in groups if group is not None]

    def _forget_saved_speed(self, keys=None) -> None:
        """Take saved (or discarded) groups out of the draft: both, or only ``keys``."""

        from cdmw.services.motion_mod_compose import COMBAT_GROUP_KEY, SPEED_GROUP_KEY

        draft = self._motion_draft()
        if draft is None:
            return
        from cdmw.services.motion_mod_compose import BLEND_GROUP_KEY

        keys = {SPEED_GROUP_KEY, COMBAT_GROUP_KEY, BLEND_GROUP_KEY} if keys is None else set(keys)
        if SPEED_GROUP_KEY in keys:
            draft.clear_speed()
        if COMBAT_GROUP_KEY in keys:
            draft.clear_combat()
            redo = getattr(self, "_combat_redo", None)
            if isinstance(redo, dict):
                redo.clear()
            if getattr(self, "_combat_shipped", None) is not None and (
                not hasattr(self, "_tab_built") or self._tab_built("animations")
            ):
                rebuild = getattr(self, "_rebuild_combat", None)
                current = getattr(self, "_combat_current_animation", None)
                if callable(rebuild):
                    rebuild(current() if callable(current) else None)
            else:
                refresh_history = getattr(self, "_refresh_history_buttons", None)
                if callable(refresh_history):
                    refresh_history()
        if BLEND_GROUP_KEY in keys:
            draft.clear_blend()

    def _close_speed_draft(self) -> None:
        unsubscribe, self._draft_unsubscribe = self._draft_unsubscribe, None
        if callable(unsubscribe):
            unsubscribe()


def _same_clip(path: str, wanted: str) -> bool:
    path = path.replace("\\", "/").lower()
    return path == wanted or path.endswith("/" + wanted.lstrip("/"))


__all__ = ["MovesSpeedMixin"]
