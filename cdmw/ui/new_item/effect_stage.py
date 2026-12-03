"""Step 5 Visual Effects: the Stage inspector tab.

Backdrop (Studio / Dark Arena / Dusk), an approximate emitter point light, a per-emitter
Solo / Mute list and "Preview in Live Edit". Everything here is viewport-only and goes to
the resident Rust preview through the host's ``set_effect_stage`` and
``set_effect_preview_controls``; nothing is written into the staged effect, a draft or a
package. Synchronous UI state only: no workers.
"""

from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from cdmw.domain.new_item.effect_stage import (
    BACKDROPS,
    MOTIONS,
    EffectStage,
    stage_notice,
    toggle_muted,
)

#: Item data role holding the emitter's source index in its layer.
EMITTER_INDEX_ROLE = Qt.ItemDataRole.UserRole + 1


class EffectStageControls(QWidget):
    """Viewport stage for judging an effect: never exported."""

    stage_changed = Signal(object)
    #: Solo request for the helper: the emitter's index, or -1 to clear.
    solo_changed = Signal(int)

    def __init__(self, host_provider: Callable[[], object], parent: Optional[QWidget] = None,
                 *, live_edit_provider: Optional[Callable[[], object]] = None) -> None:
        super().__init__(parent)
        self.setObjectName("new_item_effect_stage")
        self._host_provider = host_provider
        self._stage = EffectStage()
        self._layer = 0
        self._preview_stem = ""
        self._preview_signature: Optional[tuple] = None
        self._approximated = 0
        self._syncing = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.backdrop = QComboBox()
        self.backdrop.setObjectName("effect_stage_backdrop")
        for identifier, label in BACKDROPS:
            self.backdrop.addItem(label, identifier)
        self.backdrop.setToolTip("The viewport's backdrop. Additive fire reads best against a dark room; the "
                                 "choice never changes the exported effect.")
        self.backdrop.currentIndexChanged.connect(self._backdrop_changed)
        form.addRow("Backdrop:", self.backdrop)
        light_row = QHBoxLayout()
        self.emitter_light = QCheckBox("Light the item from the effect")
        self.emitter_light.setObjectName("effect_stage_emitter_light")
        self.emitter_light.setToolTip("An approximate coloured point light at the glowing particles. Viewport only: "
                                      "the game's own lighting of the item can differ.")
        self.emitter_light.toggled.connect(self._light_changed)
        light_row.addWidget(self.emitter_light, 1)
        self.light_intensity = QDoubleSpinBox()
        self.light_intensity.setObjectName("effect_stage_light_intensity")
        self.light_intensity.setRange(0.0, 16.0)
        self.light_intensity.setSingleStep(0.25)
        self.light_intensity.setDecimals(2)
        self.light_intensity.setValue(self._stage.light_intensity)
        self.light_intensity.setEnabled(False)
        self.light_intensity.valueChanged.connect(self._light_changed)
        light_row.addWidget(self.light_intensity)
        form.addRow("Emitter light:", light_row)
        self.bloom_strength = QDoubleSpinBox()
        self.bloom_strength.setObjectName("effect_stage_bloom_strength")
        self.bloom_strength.setRange(0.0, 2.0)
        self.bloom_strength.setSingleStep(0.05)
        self.bloom_strength.setDecimals(2)
        self.bloom_strength.setValue(self._stage.bloom_strength)
        self.bloom_strength.setToolTip("Adjust soft-knee HDR bloom glow in the preview (0.00 to 2.00). Viewport only.")
        self.bloom_strength.valueChanged.connect(lambda value: self._replace(bloom_strength=float(value)))
        form.addRow("Bloom glow:", self.bloom_strength)
        self.motion = QComboBox()
        self.motion.setObjectName("effect_stage_motion")
        for identifier, label in MOTIONS:
            self.motion.addItem(label, identifier)
        self.motion.setToolTip("Moves or swings the stage object in the viewport to inspect world-space trails. Viewport only.")
        self.motion.currentIndexChanged.connect(self._motion_changed)
        form.addRow("Motion:", self.motion)
        self.show_ground = QCheckBox("Show stage floor")
        self.show_ground.setObjectName("effect_stage_ground")
        self.show_ground.setChecked(True)
        self.show_ground.setToolTip("Show the lit studio floor beneath the stage to judge caster light and silhouettes. Viewport only.")
        self.show_ground.toggled.connect(self._ground_changed)
        form.addRow("", self.show_ground)
        self.show_spawn_guides = QCheckBox("Show spawn shells")
        self.show_spawn_guides.setObjectName("effect_stage_spawn_guides")
        self.show_spawn_guides.setChecked(False)
        self.show_spawn_guides.setToolTip("Draw 3D guide rings for surface-spawning inner and outer radius shells. Viewport only.")
        self.show_spawn_guides.toggled.connect(self._spawn_guides_changed)
        form.addRow("", self.show_spawn_guides)
        layout.addLayout(form)
        layout.addWidget(QLabel("Emitters (untick to mute in the preview):"))
        self.emitters = QListWidget()
        self.emitters.setObjectName("effect_stage_emitters")
        self.emitters.setMinimumHeight(120)
        self.emitters.itemChanged.connect(self._emitter_toggled)
        layout.addWidget(self.emitters, 1)
        buttons = QHBoxLayout()
        self.solo = QPushButton("Solo selected")
        self.solo.setObjectName("effect_stage_solo")
        self.solo.setCheckable(True)
        self.solo.setToolTip("Draw only the selected emitter. Preview only.")
        self.solo.toggled.connect(self._solo_toggled)
        self.emitters.currentRowChanged.connect(lambda _row: self._solo_toggled(self.solo.isChecked()))
        buttons.addWidget(self.solo)
        self.unmute_all = QPushButton("Show all")
        self.unmute_all.setObjectName("effect_stage_show_all")
        self.unmute_all.clicked.connect(self._show_all)
        buttons.addWidget(self.unmute_all)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self.live_edit = None
        self.notice = QLabel("")
        self.notice.setObjectName("effect_stage_notice")
        self.notice.setWordWrap(True)
        layout.addWidget(self.notice)
        self._refresh_action_buttons()
        self._refresh_notice()

    # ------------------------------------------------------------------ state

    @property
    def stage(self) -> EffectStage:
        return self._stage

    def _refresh_action_buttons(self) -> None:
        has_emitters = self.emitters.count() > 0
        has_selection = self.emitters.currentItem() is not None
        if (not has_emitters or not has_selection) and self.solo.isChecked():
            self.solo.blockSignals(True)
            self.solo.setChecked(False)
            self.solo.blockSignals(False)
        self.solo.setEnabled(has_emitters and has_selection)
        self.unmute_all.setEnabled(bool(self._stage.muted) or self.solo.isChecked())

    def set_preview(self, preview) -> None:
        """List the active layer's emitters from an :class:`EffectPreview` (or None)."""

        stem = str(getattr(preview, "stem", "") or "") if preview is not None else ""
        layer = int(getattr(preview, "active_layer", 0) or 0) if preview is not None else 0
        slots = list(getattr(preview, "editor_emitters", ()) or ()) if preview is not None else []
        emitter_identity = tuple(
            (
                int(slot.get("index", position)) if isinstance(slot, dict) else position,
                str(slot.get("name", f"Emitter {position + 1}")) if isinstance(slot, dict) else str(slot),
            )
            for position, slot in enumerate(slots)
        )
        signature = (stem, layer, emitter_identity) if preview is not None else None
        cleared_muted = False
        if (
            signature is not None
            and self._preview_signature is not None
            and signature != self._preview_signature
            and self._stage.muted
        ):
            self._stage = EffectStage(
                backdrop=self._stage.backdrop,
                emitter_light=self._stage.emitter_light,
                light_intensity=self._stage.light_intensity,
                muted=(),
                bloom_strength=self._stage.bloom_strength,
                motion=self._stage.motion,
                ground=self._stage.ground,
                spawn_guides=self._stage.spawn_guides,
            )
            cleared_muted = True
        if signature is not None:
            self._preview_signature = signature
        if stem:
            self._preview_stem = stem
        self._syncing = True
        try:
            with QSignalBlocker(self.emitters):
                self._layer = layer
                self.emitters.clear()
                for index, name in emitter_identity:
                    item = QListWidgetItem(name)
                    item.setData(EMITTER_INDEX_ROLE, index)
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    muted = (self._layer, index) in self._stage.muted
                    item.setCheckState(Qt.CheckState.Unchecked if muted else Qt.CheckState.Checked)
                    self.emitters.addItem(item)
            emitters = list(getattr(preview, "emitters", ()) or ()) if preview is not None else []
            self._approximated = sum(1 for emitter in emitters if getattr(emitter, "secondary", None))
        finally:
            self._syncing = False
        if self.solo.isChecked():
            self.solo.setChecked(False)
        if cleared_muted:
            self._publish()
        self._refresh_action_buttons()
        self._refresh_notice()

    def set_external_solo(self, source_index: int) -> None:
        """Keep Stage's Solo toggle synchronized with Emitters' Solo checkbox."""
        self.solo.blockSignals(True)
        self.emitters.blockSignals(True)
        try:
            if source_index >= 0:
                for row in range(self.emitters.count()):
                    item = self.emitters.item(row)
                    if item is not None and int(item.data(EMITTER_INDEX_ROLE)) == source_index:
                        self.emitters.setCurrentItem(item)
                        break
                self.solo.setChecked(True)
            else:
                self.solo.setChecked(False)
        finally:
            self.emitters.blockSignals(False)
            self.solo.blockSignals(False)
        self._refresh_action_buttons()

    def sync_to_host(self) -> None:
        """Push current stage state and active solo to a freshly ready host."""
        host = self._host_provider()
        setter = getattr(host, "set_effect_stage", None) if host is not None else None
        if callable(setter):
            setter(self._stage)
        if self.solo.isChecked():
            ctrl_setter = getattr(host, "set_effect_preview_controls", None) if host is not None else None
            item = self.emitters.currentItem()
            if callable(ctrl_setter) and item is not None:
                ctrl_setter(active_layer=self._layer, solo_emitter=int(item.data(EMITTER_INDEX_ROLE)))

    def _publish(self) -> None:
        host = self._host_provider()
        setter = getattr(host, "set_effect_stage", None) if host is not None else None
        if callable(setter):
            setter(self._stage)
        self._refresh_action_buttons()
        self._refresh_notice()
        self.stage_changed.emit(self._stage)

    def _refresh_notice(self) -> None:
        self.notice.setText(stage_notice(self._stage, approximated=self._approximated))

    def _replace(self, **changes) -> None:
        values = dict(backdrop=self._stage.backdrop, emitter_light=self._stage.emitter_light,
                      light_intensity=self._stage.light_intensity, muted=self._stage.muted,
                      bloom_strength=self._stage.bloom_strength, motion=self._stage.motion,
                      ground=self._stage.ground, spawn_guides=self._stage.spawn_guides)
        values.update(changes)
        self._stage = EffectStage(**values)
        self._publish()

    def set_spawn_guides(self, checked: bool) -> None:
        enabled = bool(checked)
        if enabled == self._stage.spawn_guides:
            return
        with QSignalBlocker(self.show_spawn_guides):
            self.show_spawn_guides.setChecked(enabled)
        self._replace(spawn_guides=enabled)

    def reset_backdrop_to_studio(self) -> None:
        studio_idx = self.backdrop.findData("studio")
        if studio_idx >= 0 and self.backdrop.currentIndex() != studio_idx:
            self.backdrop.setCurrentIndex(studio_idx)

    def _backdrop_changed(self, _index: int) -> None:
        self._replace(backdrop=str(self.backdrop.currentData() or "studio"))

    def _motion_changed(self, _index: int) -> None:
        self._replace(motion=str(self.motion.currentData() or "static"))

    def _ground_changed(self, checked: bool) -> None:
        self._replace(ground=bool(checked))

    def _spawn_guides_changed(self, checked: bool) -> None:
        self._replace(spawn_guides=bool(checked))

    def _light_changed(self, *_args) -> None:
        self.light_intensity.setEnabled(self.emitter_light.isChecked())
        self._replace(emitter_light=self.emitter_light.isChecked(), light_intensity=float(self.light_intensity.value()))

    def _emitter_toggled(self, item: QListWidgetItem) -> None:
        if self._syncing:
            return
        index = int(item.data(EMITTER_INDEX_ROLE))
        self._stage = toggle_muted(self._stage, self._layer, index, item.checkState() != Qt.CheckState.Checked)
        self._publish()

    def _show_all(self) -> None:
        self._syncing = True
        try:
            for row in range(self.emitters.count()):
                self.emitters.item(row).setCheckState(Qt.CheckState.Checked)
        finally:
            self._syncing = False
        if self.solo.isChecked():
            self.solo.setChecked(False)
        self._replace(muted=())

    def _solo_toggled(self, checked: bool) -> None:
        item = self.emitters.currentItem()
        if checked and item is None:
            with QSignalBlocker(self.solo):
                self.solo.setChecked(False)
            self._refresh_action_buttons()
            return
        index = int(item.data(EMITTER_INDEX_ROLE)) if checked and item is not None else -1
        host = self._host_provider()
        setter = getattr(host, "set_effect_preview_controls", None) if host is not None else None
        if callable(setter):
            setter(active_layer=self._layer, solo_emitter=index)
        self._refresh_action_buttons()
        self.solo_changed.emit(index)


__all__ = ["EMITTER_INDEX_ROLE", "EffectStageControls"]
