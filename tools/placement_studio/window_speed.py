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
        draft = self._motion_draft()
        if draft is not None:
            self._draft_unsubscribe = draft.subscribe(self._on_motion_draft_changed)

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
        if workspace is not None and hasattr(workspace, "page_shown"):
            workspace.page_shown("animation")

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
        if not clip:
            return
        self._request_move_sounds(clip)
        current = getattr(self, "_playback_entry", None)
        wanted = clip.replace("\\", "/").lower()
        self._speed_preview_clip = clip
        if current is not None and _same_clip(current.path, wanted) and playback is not None and playback.loaded:
            playback.speed = self._speed_preview_factor
            self._show_speed_rate()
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
        self.statusBar().showMessage(
            f"Playing {playback.label} at {playback.speed:g}x (the game applies a move's factor inside its "
            "speed windows only).")

    def _apply_speed_preview_rate(self) -> None:
        """Called after a clip loads: a clip chosen from Speed plays at its factor, others at 1x."""

        playback = getattr(self, "_playback", None)
        entry = getattr(self, "_playback_entry", None)
        if playback is None:
            return
        wanted = self._speed_preview_clip.replace("\\", "/").lower()
        if wanted and entry is not None and _same_clip(entry.path, wanted):
            playback.speed = self._speed_preview_factor
            self._show_speed_rate()
        else:
            playback.speed = 1.0

    # ── Your mod ────────────────────────────────────────────────────

    def _speed_entries(self) -> tuple:
        draft = self._motion_draft()
        return draft.speed_entries() if draft is not None else ()

    def _speed_summary_groups(self) -> list:
        from cdmw.services.motion_mod_compose import speed_group_summary

        entries = self._speed_entries()
        return [speed_group_summary(entries)] if entries else []

    def _speed_save_groups(self, include) -> list:
        """The speed group with its chart transforms; reads the shipped charts (on save only)."""

        from cdmw.services.motion_mod_compose import SPEED_GROUP_KEY, speed_edit_group

        entries = self._speed_entries()
        if not entries or SPEED_GROUP_KEY not in include:
            return []
        services = getattr(self, "_motion_services", None)
        reader = getattr(services, "chart_reader", None)
        if not callable(reader):
            raise ValueError("Animation speed changes need CDMW's game archives to be saved.")
        group = speed_edit_group(entries, reader())
        return [group] if group is not None else []

    def _forget_saved_speed(self) -> None:
        draft = self._motion_draft()
        if draft is not None:
            draft.clear()

    def _close_speed_draft(self) -> None:
        unsubscribe, self._draft_unsubscribe = self._draft_unsubscribe, None
        if callable(unsubscribe):
            unsubscribe()


def _same_clip(path: str, wanted: str) -> bool:
    path = path.replace("\\", "/").lower()
    return path == wanted or path.endswith("/" + wanted.lstrip("/"))


__all__ = ["MovesSpeedMixin"]
