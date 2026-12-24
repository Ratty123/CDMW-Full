"""Click-to-audition: a waveform strip with loop points and cue markers, and a small player.

Decoding runs on the studio's `audition` lane (vgmstream to a cached WAV); this widget only
paints the envelope it is handed and plays the finished file.
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

try:  # QtMultimedia is optional in some builds; audition then only shows the waveform.
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
except ImportError:  # pragma: no cover - depends on the PySide6 build
    QAudioOutput = None
    QMediaPlayer = None


def _seconds(value: float) -> str:
    value = max(0.0, float(value))
    return f"{int(value // 60)}:{value % 60:05.2f}"


class WaveformView(QWidget):
    """Peak envelope with the loop region shaded and cue markers drawn as ticks."""

    seek_requested = Signal(float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("audioStudioWaveform")
        self.setMinimumHeight(48)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.envelope: tuple[float, ...] = ()
        self.duration = 0.0
        self.loop: tuple[float, float] | None = None
        self.markers: tuple[tuple[float, str], ...] = ()
        self.position = 0.0

    def set_waveform(self, envelope, duration: float, loop=None, markers=()) -> None:
        self.envelope = tuple(float(value) for value in envelope)
        self.duration = max(0.0, float(duration))
        self.loop = tuple(loop) if loop else None
        self.markers = tuple(markers)
        self.position = 0.0
        self.update()

    def clear(self) -> None:
        self.set_waveform((), 0.0)

    def set_position(self, seconds: float) -> None:
        self.position = max(0.0, float(seconds))
        self.update()

    def _x(self, seconds: float) -> float:
        if self.duration <= 0:
            return 0.0
        return self.width() * min(1.0, max(0.0, seconds / self.duration))

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if self.duration > 0 and self.width() > 0:
            self.seek_requested.emit(self.duration * min(1.0, max(0.0, event.position().x() / self.width())))
        super().mousePressEvent(event)

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        try:
            palette = self.palette()
            painter.fillRect(self.rect(), palette.base())
            width, height = self.width(), self.height()
            middle = height / 2.0
            if self.loop and self.duration > 0:
                shade = QColor(palette.highlight().color())
                shade.setAlpha(40)
                painter.fillRect(QRectF(self._x(self.loop[0]), 0, self._x(self.loop[1]) - self._x(self.loop[0]), height), shade)
            if self.envelope:
                painter.setPen(QPen(palette.text().color(), 1))
                count = len(self.envelope)
                for index, peak in enumerate(self.envelope):
                    x = width * index / count
                    reach = peak * (middle - 2)
                    painter.drawLine(QPointF(x, middle - reach), QPointF(x, middle + reach))
            else:
                painter.setPen(palette.placeholderText().color())
                painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Choose a sound and press Play")
            marker_pen = QPen(palette.highlight().color(), 1, Qt.PenStyle.DashLine)
            painter.setPen(marker_pen)
            for seconds, _label in self.markers:
                x = self._x(seconds)
                painter.drawLine(QPointF(x, 0), QPointF(x, height))
            if self.duration > 0:
                painter.setPen(QPen(palette.highlight().color(), 2))
                x = self._x(self.position)
                painter.drawLine(QPointF(x, 0), QPointF(x, height))
        finally:
            painter.end()


class AuditionPanel(QWidget):
    """Waveform, Play/Stop and a status line for the sound last decoded."""

    play_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("audioStudioAudition")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.waveform = WaveformView(self)
        layout.addWidget(self.waveform)
        row = QHBoxLayout()
        self.play_button = QPushButton("Play")
        self.play_button.setObjectName("audioStudioPlayButton")
        self.pause_button = QPushButton("Pause")
        self.pause_button.setObjectName("audioStudioPauseButton")
        self.pause_button.setEnabled(False)
        self.stop_button = QPushButton("Stop")
        self.stop_button.setObjectName("audioStudioStopButton")
        self.time_label = QLabel("0:00.00 / 0:00.00")
        self.time_label.setObjectName("audioStudioTimeLabel")
        self.volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setObjectName("audioStudioVolumeSlider")
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(85)
        self.volume_slider.setMaximumWidth(90)
        self.volume_slider.setToolTip("Playback volume")
        self.status_label = QLabel("")
        self.status_label.setObjectName("HintLabel")
        self.status_label.setWordWrap(True)
        row.addWidget(self.play_button)
        row.addWidget(self.pause_button)
        row.addWidget(self.stop_button)
        row.addWidget(self.time_label)
        row.addWidget(self.volume_slider)
        row.addWidget(self.status_label, 1)
        layout.addLayout(row)
        self._row = row
        self.wav_path = ""
        self._duration_seconds = 0.0
        self.player = None
        self.audio_output = None
        if QMediaPlayer is not None and QAudioOutput is not None:
            self.audio_output = QAudioOutput(self)
            self.audio_output.setVolume(self.volume_slider.value() / 100.0)
            self.player = QMediaPlayer(self)
            self.player.setAudioOutput(self.audio_output)
            self.player.positionChanged.connect(self._on_position_changed)
            self.player.playbackStateChanged.connect(self._on_playback_state_changed)
            self.volume_slider.valueChanged.connect(lambda value: self.audio_output.setVolume(value / 100.0))
            self.waveform.seek_requested.connect(lambda seconds: self.player.setPosition(int(seconds * 1000)))
        self.play_button.clicked.connect(self.play_requested.emit)
        self.pause_button.clicked.connect(self.toggle_pause)
        self.stop_button.clicked.connect(self.stop)

    def add_tools(self, *widgets: QWidget) -> None:
        """What else can be done with the chosen sound, at the right end of the row."""

        for widget in widgets:
            self._row.addWidget(widget)

    def _on_position_changed(self, ms: int) -> None:
        seconds = max(0.0, ms / 1000.0)
        self.waveform.set_position(seconds)
        self.time_label.setText(f"{_seconds(seconds)} / {_seconds(self._duration_seconds)}")

    def _on_playback_state_changed(self, state) -> None:
        if QMediaPlayer is None:
            return
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        paused = state == QMediaPlayer.PlaybackState.PausedState
        self.pause_button.setEnabled((playing or paused) and bool(self.wav_path))
        self.pause_button.setText("Resume" if paused else "Pause")

    def toggle_pause(self) -> None:
        if self.player is None or QMediaPlayer is None:
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        elif self.player.playbackState() == QMediaPlayer.PlaybackState.PausedState:
            self.player.play()

    def show_decoding(self, what: str) -> None:
        self.stop()
        self.status_label.setText(f"Decoding {what}...")

    def show_error(self, message: str) -> None:
        self.status_label.setText(message)

    def show_result(self, result, *, autoplay: bool = True) -> None:
        """Shows an `AuditionResult` and plays it."""

        self.wav_path = str(result.wav_path)
        self._duration_seconds = max(0.0, float(result.duration_seconds))
        self.waveform.set_waveform(result.envelope, result.duration_seconds, result.loop, result.markers)
        self.time_label.setText(f"0:00.00 / {_seconds(self._duration_seconds)}")
        parts = [f"{_seconds(result.duration_seconds)}"]
        if result.detail:
            parts.append(result.detail)
        if result.loop:
            parts.append(f"loop {_seconds(result.loop[0])}-{_seconds(result.loop[1])}")
        if result.markers:
            parts.append(f"{len(result.markers)} cue marker(s)")
        self.status_label.setText(" | ".join(parts))
        if autoplay:
            self.play()

    def play(self) -> None:
        if self.player is None or not self.wav_path:
            return
        self.player.setSource(QUrl.fromLocalFile(self.wav_path))
        self.player.play()

    def stop(self) -> None:
        if self.player is not None:
            self.player.stop()
            self.waveform.set_position(0.0)
            self.time_label.setText(f"0:00.00 / {_seconds(self._duration_seconds)}")
            self.pause_button.setText("Pause")
            self.pause_button.setEnabled(False)

    def release_media(self) -> None:
        """Lets go of the WAV file so the cache can be cleared (Windows keeps open files locked)."""

        if self.player is not None:
            self.player.stop()
            self.player.setSource(QUrl())
        self.wav_path = ""


__all__ = ["AuditionPanel", "WaveformView"]
