"""Compact controls for the resident effect simulation."""
from PySide6.QtWidgets import QCheckBox, QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QDoubleSpinBox, QSpinBox, QComboBox, QLabel, QSizePolicy


class EffectPlaybackControls(QWidget):
    def __init__(self, placement):
        super().__init__(placement)
        self.setObjectName('effect_playback_controls')
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.placement = placement
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        restart = QPushButton('Restart')
        restart.setToolTip('Replay the effect from the beginning.')
        restart.clicked.connect(self.restart)
        self.loop = QCheckBox('Loop')
        self.loop.setChecked(True)
        self.loop.setToolTip('Replay an effect that plays once after it finishes. Continuous effects keep running either way.')
        self.loop.toggled.connect(lambda _checked: self._send_loop())
        #: one play of the shown effect plus a short rest; 0 for a continuous effect
        self._replay_seconds = 0.0
        self.speed = QDoubleSpinBox()
        self.speed.setRange(0.05, 4.0)
        self.speed.setValue(1.0)
        self.speed.setSuffix('×')
        self.speed.setToolTip('Preview playback speed; exported simulation settings are unchanged.')
        self.speed.valueChanged.connect(lambda v: self.send(speed=v))
        seek = QWidget()
        seek_row = QHBoxLayout(seek)
        seek_row.setContentsMargins(0, 0, 0, 0)
        seek_row.setSpacing(4)
        seek_row.addWidget(QLabel('Seek'))
        self._syncing_time = False
        self._last_seek_value = 0.0
        self.time = QDoubleSpinBox()
        self.time.setRange(0, 3600)
        self.time.setDecimals(2)
        self.time.setSingleStep(0.05)
        self.time.setSuffix(' s')
        self.time.valueChanged.connect(self._on_time_changed)
        self.time.editingFinished.connect(self._on_time_editing_finished)
        seek_row.addWidget(self.time)
        self.seed = QSpinBox()
        self.seed.setRange(0, 9999)
        self.seed.setPrefix('Seed ')
        self.seed.setToolTip('Repeatable random seed for comparing effects.')
        self.seed.valueChanged.connect(lambda v: self.send(seed=v))
        self.quality = QComboBox()
        for name, budget in (('Draft', 64), ('Normal', 256), ('High', 1024), ('Ultra', 2048)):
            self.quality.addItem(name, budget)
        self.quality.setCurrentIndex(1)
        self.quality.setToolTip('Preview particle limit per emitter; the whole scene remains limited to 32,768 drawing instances.')
        self.quality.currentIndexChanged.connect(lambda _: self.send(quality=self.quality.currentData()))
        self.surface = QComboBox()
        for title, target in (
            ('Surface: Item', 0),
            ('Surface: Character', 1),
            ('Surface: None', 2),
            ('Surface: Test Shell', 3),
        ):
            self.surface.addItem(title, target)
        self.surface.setToolTip(
            'Preview surface for attached particles. None suppresses surface emitters; '
            'Test Shell is a preview-only stand-in sized to each emitter’s inner/outer radius band. '
            'This selection does not change the exported game target binding.'
        )
        self.surface.currentIndexChanged.connect(self._on_surface_changed)
        self._controls = (restart, self.loop, self.speed, seek, self.seed, self.quality, self.surface)
        self._columns = 0
        for control in self._controls:
            control.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self._reflow(self.width())
        self.setEnabled(callable(getattr(placement.host, 'set_effect_preview_controls', None)))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._reflow(event.size().width())

    def _reflow(self, width):
        layout = self.layout()
        required = sum(control.sizeHint().width() for control in self._controls) + 4 * (len(self._controls) - 1)
        columns = len(self._controls) if width >= required else 3
        if columns == self._columns:
            return
        self._columns = columns
        while layout.count():
            old_row = layout.takeAt(0).layout()
            while old_row.count():
                old_row.takeAt(0)
            old_row.deleteLater()
        for start in range(0, len(self._controls), columns):
            row = QHBoxLayout()
            row.setSpacing(4)
            for control in self._controls[start:start + columns]:
                row.addWidget(control)
            row.addStretch(1)
            layout.addLayout(row)
        self.updateGeometry()

    def send(self, **values):
        host = self.placement.host
        setter = getattr(host, 'set_effect_preview_controls', None)
        if callable(setter):
            setter(**values)

    def set_replay_seconds(self, seconds):
        """The shown effect's length for Loop; 0 when it keeps running by itself."""
        self._replay_seconds = max(0.0, float(seconds or 0.0))
        if self._replay_seconds > 0.0:
            self.loop.setToolTip(
                f'Replay this one-shot effect every {self._replay_seconds:.2f} s after it finishes.'
            )
        else:
            self.loop.setToolTip(
                'Replay an effect that plays once after it finishes. Continuous effects keep running either way.'
            )
        self._send_loop()

    def _send_loop(self):
        self.send(loop_seconds=self._replay_seconds if self.loop.isChecked() else 0.0)

    def _on_surface_changed(self, _index=0):
        self.send(surface_target=self.surface.currentData())
        refresh = getattr(self.placement, '_refresh_surface_spawn_banner', None)
        if callable(refresh):
            refresh()

    def select_surface_target(self, target: int) -> bool:
        index = self.surface.findData(int(target))
        if index < 0:
            return False
        if self.surface.currentIndex() != index:
            self.surface.setCurrentIndex(index)
        return True

    def sync_to_host(self):
        self.send(
            speed=self.speed.value(),
            loop_seconds=self._replay_seconds if self.loop.isChecked() else 0.0,
            seed=self.seed.value(),
            quality=self.quality.currentData(),
            surface_target=self.surface.currentData(),
        )

    def _on_time_changed(self, _value):
        if not self._syncing_time:
            self.seek()

    def _on_time_editing_finished(self):
        current = float(self.time.value())
        if abs(current - self._last_seek_value) > 1e-6:
            self.seek()

    def restart(self):
        self._syncing_time = True
        try:
            self.time.setValue(0)
        finally:
            self._syncing_time = False
        self._last_seek_value = 0.0
        self.send(time_seconds=0)
        self.placement.pause_button.setChecked(False)

    def seek(self):
        self._last_seek_value = float(self.time.value())
        self.placement.pause_button.setChecked(True)
        self.send(time_seconds=self._last_seek_value)
