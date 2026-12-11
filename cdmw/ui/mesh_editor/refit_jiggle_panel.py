"""Build Mod's **Transfer body jiggle (Experimental)** settings for Morph & Refit outfits."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QListWidget,
    QListWidgetItem, QPushButton, QSlider, QVBoxLayout, QWidget,
)

from cdmw.domain.mesh.jiggle_transfer import DEFAULT_MAX_DISTANCE, JiggleTransferSettings
from cdmw.services.mesh_service_morph_jiggle import JiggleTransferHistory



class RefitJiggleTransferPanel(QGroupBox):
    """Edits a copy of the session's transfer history; the caller saves it back on accept."""

    validation_changed = Signal()

    def __init__(self, parent: QWidget | None = None, *, history: JiggleTransferHistory | None = None,
                 part_names: tuple[str, ...] = ()):
        super().__init__(parent)
        self.setObjectName("mesh_refit_jiggle_transfer")
        self.setTitle(self.tr("Transfer body jiggle (Experimental)"))
        self.history = history if history is not None else JiggleTransferHistory()
        self._loading = False
        layout = QVBoxLayout(self)
        self.enabled_box = QCheckBox(self.tr("Transfer the body's jiggle to the outfit"), self)
        self.enabled_box.setObjectName("mesh_refit_jiggle_enabled")
        layout.addWidget(self.enabled_box)
        badge = QLabel(self.tr(
            "Experimental: copies the reference body's skin-softness and bounce behavior onto fitted clothing "
            "surfaces at every detail level (LOD), and blends body jiggle-bone weights where the outfit supports "
            "those bones. Test in game; preview the result in the Jiggle tab under Show jiggle regions and "
            "Jiggle motion preview."), self)
        badge.setObjectName("mesh_refit_jiggle_badge")
        badge.setWordWrap(True)
        layout.addWidget(badge)
        form = QFormLayout()
        strength_row = QHBoxLayout()
        self.strength = QSlider(Qt.Orientation.Horizontal, self)
        self.strength.setObjectName("mesh_refit_jiggle_strength")
        self.strength.setRange(0, 100)
        self.strength_label = QLabel(self)
        strength_row.addWidget(self.strength, 1)
        strength_row.addWidget(self.strength_label)
        form.addRow(self.tr("Strength"), strength_row)
        self.distance = QDoubleSpinBox(self)
        self.distance.setObjectName("mesh_refit_jiggle_distance")
        self.distance.setRange(1.0, 500.0)
        self.distance.setDecimals(0)
        self.distance.setSuffix(self.tr(" mm"))
        form.addRow(self.tr("Max surface distance"), self.distance)
        self.region = QComboBox(self)
        self.region.setObjectName("mesh_refit_jiggle_region")
        for key, label in (("all", self.tr("All")), ("upper", self.tr("Upper body")),
                           ("lower", self.tr("Lower body")), ("selected", self.tr("Selected parts"))):
            self.region.addItem(label, key)
        form.addRow(self.tr("Region"), self.region)
        layout.addLayout(form)
        self.parts = QListWidget(self)
        self.parts.setObjectName("mesh_refit_jiggle_parts")
        self.parts.setMaximumHeight(110)
        for name in part_names:
            self.parts.addItem(name)
            item = self.parts.item(self.parts.count() - 1)
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
        layout.addWidget(self.parts)
        self.rigid = QCheckBox(self.tr("Leave Rigid component pieces unchanged"), self)
        self.rigid.setObjectName("mesh_refit_jiggle_rigid")
        self.weights = QCheckBox(self.tr("Blend jiggle-bone weights"), self)
        self.weights.setObjectName("mesh_refit_jiggle_weights")
        layout.addWidget(self.rigid)
        layout.addWidget(self.weights)
        buttons = QHBoxLayout()
        self.undo_button = QPushButton(self.tr("Undo"), self)
        self.undo_button.setObjectName("mesh_refit_jiggle_undo")
        self.redo_button = QPushButton(self.tr("Redo"), self)
        self.redo_button.setObjectName("mesh_refit_jiggle_redo")
        self.restore_button = QPushButton(self.tr("Restore original jiggle"), self)
        self.restore_button.setObjectName("mesh_refit_jiggle_restore")
        for button in (self.undo_button, self.redo_button, self.restore_button):
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.problem = QLabel(self)
        self.problem.setObjectName("mesh_refit_jiggle_problem")
        self.problem.setWordWrap(True)
        layout.addWidget(self.problem)
        self.enabled_box.toggled.connect(self._edited)
        self.strength.valueChanged.connect(self._strength_text)
        self.strength.sliderReleased.connect(self._edited)
        self.strength.valueChanged.connect(lambda _v: None if self.strength.isSliderDown() else self._edited())
        self.distance.editingFinished.connect(self._edited)
        self.region.currentIndexChanged.connect(self._edited)
        self.parts.itemChanged.connect(self._edited)
        self.rigid.toggled.connect(self._edited)
        self.weights.toggled.connect(self._edited)
        self.undo_button.clicked.connect(self._undo)
        self.redo_button.clicked.connect(self._redo)
        self.restore_button.clicked.connect(self._restore)
        self._show(self.history.current)

    # -- widgets <-> settings -----------------------------------------------------------------

    def _strength_text(self, value: int) -> None:
        self.strength_label.setText(f"{value}%")

    def _show(self, settings: JiggleTransferSettings | None) -> None:
        # History only contains validated settings. Discard errors from an
        # unfinished selection before publishing Undo, Redo or Restore.
        self.problem.clear()
        self._loading = True
        try:
            shown = settings or JiggleTransferSettings()
            self.enabled_box.setChecked(settings is not None)
            self.strength.setValue(round(shown.strength * 100))
            self._strength_text(self.strength.value())
            self.distance.setValue(round(shown.max_distance * 1000))
            self.region.setCurrentIndex(max(0, self.region.findData(shown.region)))
            wanted = {name.casefold() for name in shown.selected_parts}
            for row in range(self.parts.count()):
                item = self.parts.item(row)
                item.setCheckState(Qt.CheckState.Checked if item.text().casefold() in wanted else Qt.CheckState.Unchecked)
            self.rigid.setChecked(shown.exclude_rigid)
            self.weights.setChecked(shown.blend_bone_weights)
        finally:
            self._loading = False
        self._refresh()

    def _widget_settings(self) -> JiggleTransferSettings | None:
        if not self.enabled_box.isChecked():
            return None
        parts = tuple(self.parts.item(row).text() for row in range(self.parts.count())
                      if self.parts.item(row).checkState() == Qt.CheckState.Checked)
        region = str(self.region.currentData() or "all")
        return JiggleTransferSettings(
            strength=self.strength.value() / 100.0, max_distance=self.distance.value() / 1000.0,
            region=region, selected_parts=parts if region == "selected" else (),
            exclude_rigid=self.rigid.isChecked(), blend_bone_weights=self.weights.isChecked())

    def _edited(self, *_args) -> None:
        if self._loading:
            return
        self.problem.clear()
        try:
            settings = self._widget_settings()
        except ValueError as exc:
            self.problem.setText(str(exc))
            self._refresh()
            return
        if settings != self.history.current:
            if settings is None:
                self.history.restore()
            else:
                self.history.apply(settings)
        self._refresh()

    def _refresh(self) -> None:
        on = self.enabled_box.isChecked()
        for widget in (self.strength, self.distance, self.region, self.rigid, self.weights):
            widget.setEnabled(on)
        self.parts.setVisible(on and self.region.currentData() == "selected")
        self.undo_button.setEnabled(self.history.can_undo)
        self.redo_button.setEnabled(self.history.can_redo)
        self.restore_button.setEnabled(self.history.current is not None)
        self.validation_changed.emit()

    def _undo(self) -> None:
        self._show(self.history.undo())

    def _redo(self) -> None:
        self._show(self.history.redo())

    def _restore(self) -> None:
        self.history.restore()
        self._show(None)

    # -- result --------------------------------------------------------------------------------

    def settings(self) -> JiggleTransferSettings | None:
        """The current transfer, or None; raises ValueError when the widgets are invalid."""
        if self.problem.text():
            raise ValueError(self.problem.text())
        return self.history.current

    def valid(self) -> bool:
        return not self.problem.text()


__all__ = ["DEFAULT_MAX_DISTANCE", "RefitJiggleTransferPanel"]
