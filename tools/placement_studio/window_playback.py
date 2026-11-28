"""The playback strip: load a `.paa` and watch the rig — and its sockets — move.

Placement is judged in the bind pose today, which is the one frame where a bad placement is
least likely to show. Posing the rig from a real clip puts every socket and attachment
marker where the animation actually carries it, so clipping and orientation can be seen in
the draw rather than inferred from a rest pose.

The playhead is driven by a timer that advances by elapsed wall time, not by a fixed step
per tick, so a heavy repaint slows the render rather than the animation.
"""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSlider,
    QWidget,
)

from .playback import Playback, PlaybackError, PREVIEW_TICK_MS


class _ElidedLabel(QLabel):
    """Single-line status label that elides overflow with an ellipsis and keeps full text in a tooltip."""

    def __init__(self, text: str = "", parent=None) -> None:
        super().__init__(parent)
        self._full_text = str(text)
        self.setText(self._full_text)

    def setText(self, text: str) -> None:  # noqa: N802 - Qt override
        self._full_text = str(text or "")
        self._apply_elide()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        self._apply_elide()

    def _apply_elide(self) -> None:
        avail = self.contentsRect().width()
        if avail > 4 and self._full_text:
            elided = self.fontMetrics().elidedText(self._full_text, Qt.TextElideMode.ElideRight, avail)
        else:
            elided = self._full_text
        super().setText(elided)
        self.setToolTip(self._full_text if elided != self._full_text else "")


class PlaybackMixin:
    """Animation playback controls. Mixed into `PlacementStudioWindow`."""

    def _build_playback_row(self) -> QWidget:
        self._playback = Playback()
        self._playback_timer = QTimer(self)
        self._playback_timer.setTimerType(Qt.PreciseTimer)
        # Keep one timer running: restarting it after every paint adds Windows
        # event-dispatch delays that change when a popup menu is open.
        self._playback_timer.setInterval(PREVIEW_TICK_MS)
        self._playback_timer.timeout.connect(self._on_playback_tick)
        self._playback_last_tick = 0.0
        self._playback_paint_pending = False
        self._viewport.frame_painted.connect(self._on_playback_painted)
        self._scrub_timer = QTimer(self)
        self._scrub_timer.setSingleShot(True)
        self._scrub_timer.setTimerType(Qt.PreciseTimer)
        self._scrub_timer.setInterval(PREVIEW_TICK_MS)
        self._scrub_timer.timeout.connect(self._apply_playback_frame)

        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)

        self._playback_load_button = QPushButton("Load clip…")
        self._playback_load_button.setToolTip("Open a .paa motion clip and pose the rig with it")
        self._playback_load_button.clicked.connect(self._on_playback_load)
        layout.addWidget(self._playback_load_button)

        self._playback_play_button = QPushButton("Play")
        self._playback_play_button.setEnabled(False)
        self._playback_play_button.clicked.connect(self._on_playback_toggle)
        layout.addWidget(self._playback_play_button)

        self._playback_slider = QSlider(Qt.Horizontal)
        self._playback_slider.setMinimum(0)
        self._playback_slider.setMaximum(0)
        self._playback_slider.setEnabled(False)
        self._playback_slider.valueChanged.connect(self._on_playback_scrub)
        self._playback_slider.sliderPressed.connect(self._on_scrub_started)
        self._playback_slider.sliderReleased.connect(self._on_scrub_finished)
        layout.addWidget(self._playback_slider, 1)

        self._playback_loop_box = QCheckBox("Loop")
        self._playback_loop_box.setChecked(True)
        self._playback_loop_box.toggled.connect(self._on_playback_loop)
        layout.addWidget(self._playback_loop_box)

        self._play_sounds_box = QCheckBox("Sounds")
        self._play_sounds_box.setObjectName("playbackSoundsBox")
        self._play_sounds_box.setChecked(True)
        self._play_sounds_box.setToolTip("Play decoded timeline SoundEvent audio in sync with viewport playback.")
        self._play_sounds_box.toggled.connect(self._on_play_sounds_toggled)
        layout.addWidget(self._play_sounds_box)

        self._playback_rest_button = QPushButton("Bind pose")
        self._playback_rest_button.setToolTip("Drop the clip and return the rig to its rest pose")
        self._playback_rest_button.setEnabled(False)
        self._playback_rest_button.clicked.connect(self._on_playback_clear)
        layout.addWidget(self._playback_rest_button)

        self._playback_label = _ElidedLabel("No clip loaded")
        self._playback_label.setMinimumWidth(0)
        self._playback_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        layout.addWidget(self._playback_label, 1)
        return row

    def _fit_ground_to_clip(self, clip) -> None:
        """No-op: the room is a fixed size now, and the camera tracks the character."""

        return

    def _playhead_moving(self) -> bool:
        """True while playing or mid-drag — when a clipping number cannot be read anyway."""

        playback = getattr(self, "_playback", None)
        if playback is not None and playback.playing:
            return True
        slider = getattr(self, "_playback_slider", None)
        return slider is not None and slider.isSliderDown()

    # ── actions ─────────────────────────────────────────────────────

    def _on_playback_load(self) -> None:
        if self._session is None or not self._session.has_skeleton:
            self.statusBar().showMessage("Load a character model before a motion clip.")
            return
        start = str(self._playback_start_dir())
        path, _filter = QFileDialog.getOpenFileName(
            self, "Open motion clip", start, "Crimson Desert motion (*.paa);;All files (*)"
        )
        if not path:
            return
        from .clips import ClipEntry
        source = Path(path)
        self._play_clip_entry(ClipEntry(source.as_posix(), "", "", False, source))

    def _playback_start_dir(self) -> Path:
        """Prefer the extracted vanilla motion tree; it is where the clips actually are."""

        from .corpus import baseline_root

        for candidate in (baseline_root() / "character" / "motion", baseline_root()):
            if candidate.is_dir():
                return candidate
        return Path.home()

    def _on_playback_toggle(self) -> None:
        if not self._playback.loaded:
            return
        if not self._playback.playing and getattr(self, "_live_mocap_active", False):
            stop_live = getattr(self, "_stop_live_mocap", None)
            if callable(stop_live):
                stop_live(hide_panel=False, restore_pose=False)
        self._scrub_timer.stop()
        self._playback_paint_pending = False
        self._playback.playing = not self._playback.playing
        self._playback_play_button.setText("Pause" if self._playback.playing else "Play")
        viewport = getattr(self, "_viewport", None)
        if viewport is not None and hasattr(viewport, "set_moving"):
            viewport.set_moving(self._playback.playing)
        if self._playback.playing:
            self._playback_last_tick = time.monotonic()
            self._playback_timer.setInterval(PREVIEW_TICK_MS)
            self._playback_timer.start()
        else:
            self._playback_timer.stop()
            stop_sounds = getattr(self, "_stop_active_sound_effects", None)
            if callable(stop_sounds):
                stop_sounds()

    def _on_play_sounds_toggled(self, checked: bool) -> None:
        if not checked:
            stop_sounds = getattr(self, "_stop_active_sound_effects", None)
            if callable(stop_sounds):
                stop_sounds()

    def _on_playback_loop(self, checked: bool) -> None:
        self._playback.looping = bool(checked)

    def _on_playback_scrub(self, value: int) -> None:
        if not self._playback.loaded or self._playback.playing:
            return
        self._playback.seek(float(value))
        if self._playback_slider.isSliderDown():
            if not self._scrub_timer.isActive():
                self._scrub_timer.start()
        else:
            self._apply_playback_frame()

    def _on_scrub_started(self) -> None:
        self._viewport.set_moving(True)

    def _on_scrub_finished(self) -> None:
        self._scrub_timer.stop()
        self._viewport.set_moving(self._playback.playing)
        if self._playback.loaded and not self._playback.playing:
            self._apply_playback_frame()

    def _stop_playback(self) -> None:
        self._playback_timer.stop()
        self._scrub_timer.stop()
        self._playback.playing = False
        self._playback_paint_pending = False
        self._viewport.set_moving(False)
        self._playback_play_button.setText("Play")
        stop_sounds = getattr(self, "_stop_active_sound_effects", None)
        if callable(stop_sounds):
            stop_sounds()

    def _on_playback_clear(self) -> None:
        self._stop_playback()
        self._playback.clear()
        self._playback_entry = None
        self._playback_play_button.setText("Play")
        self._playback_play_button.setEnabled(False)
        self._playback_slider.blockSignals(True)
        self._playback_slider.setValue(0)
        self._playback_slider.blockSignals(False)
        self._playback_slider.setEnabled(False)
        self._playback_rest_button.setEnabled(False)
        if self._session is not None:
            self._session.clear_pose()
        self._playback_label.setText("No clip loaded")
        self._refresh_scene()
        update_overlay = getattr(self, "_update_combat_overlay", None)
        if callable(update_overlay):
            update_overlay(sample=True)

    def _on_playback_tick(self) -> None:
        if not self._playback.playing or not self._playback.loaded:
            self._stop_playback()
            return
        # A deferred mesh layer must finish painting before we pose again. Keep
        # the previous timestamp so skipped ticks still count as animation time.
        if self._playback_paint_pending:
            return
        now = time.monotonic()
        elapsed = now - (self._playback_last_tick or now)
        self._playback_last_tick = now
        continuing, prev_s, curr_s = self._playback.advance_step(elapsed)
        if not continuing:
            self._stop_playback()
        is_hidden = getattr(self._viewport, "isHidden", None)
        viewport_hidden = bool(is_hidden()) if callable(is_hidden) else False
        self._playback_paint_pending = self._playback.playing and not viewport_hidden
        self._apply_playback_frame()
        if self._play_sounds_box.isChecked():
            trigger = getattr(self, "_trigger_combat_sounds_in_window", None)
            if callable(trigger):
                trigger(prev_s, curr_s)

    def _on_playback_painted(self, paint_seconds: float) -> None:
        if not self._playback.playing or not self._playback_paint_pending:
            return
        self._playback_paint_pending = False

    def _apply_playback_frame(self) -> None:
        """Pose the session and repaint. The single place playback touches the scene."""

        if self._session is None or not self._playback.loaded:
            return
        try:
            self._session.apply_pose(self._playback.clip, self._playback.frame)
        except PlaybackError as error:
            self._stop_playback()
            self.statusBar().showMessage(f"Playback stopped: {error}")
            return
        frame = int(round(self._playback.frame))
        if self._playback_slider.value() != frame:
            self._playback_slider.blockSignals(True)
            self._playback_slider.setValue(frame)
            self._playback_slider.blockSignals(False)
        self._playback_label.setText(self._playback.summary())
        self._refresh_scene()
        follow = getattr(self, "_on_editor_frame", None)
        if follow is not None:
            follow()
        combat = getattr(self, "_sync_combat_playhead", None)
        if combat is not None:
            combat()
