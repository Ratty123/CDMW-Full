"""Morph & Refit **Cross-Body / Port Outfit**: shown when Load body picks another rig's body.

The bone match and proportion summary are computed on a worker thread from the
two skeletons. The user ports the outfit (stored on the session, so Fit uses
the alias-aware reference body and Build Mod keeps weights on target-valid
palette slots), fits without porting, or cancels the load.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import PurePosixPath

from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from cdmw.domain.mesh.cross_body import CrossBodySettings
from cdmw.ui.mesh_editor.refit_background import RefitBackgroundRunner

_RIG_LABELS = {"1_phm": "Kliff (1_phm)", "2_phw": "Damiane (2_phw)", "14_ptm": "Oongka (14_ptm)"}


def rig_label(rig: str) -> str:
    name = PurePosixPath(rig).name
    return _RIG_LABELS.get(name, name)


def _tr(text: str) -> str:
    return QCoreApplication.translate("PortOutfitDialog", text)


def summary_text(summary: dict) -> str:
    rows = [_tr("{exact} bones match exactly, {alias} by spelling (case, spaces, zero padding); "
                "{folded} fold to an ancestor").format(
        exact=summary.get("exact", 0), alias=summary.get("alias", 0), folded=len(summary.get("source_only", ())))]
    if summary.get("ambiguous"):
        rows.append(_tr("Ambiguous, not matched: {names}").format(names=", ".join(summary["ambiguous"][:8])))
    if summary.get("source_only"):
        rows.append(_tr("Only on the outfit's rig: {names}").format(names=", ".join(summary["source_only"][:8])))
    proportions = summary.get("proportions", {})
    labels = {"height": _tr("height"), "shoulder_width": _tr("shoulders"), "hip_width": _tr("hips"),
              "torso_length": _tr("torso"), "arm_length": _tr("arms"), "leg_length": _tr("legs")}
    shown = []
    for key, label in labels.items():
        ratio = proportions.get(key, {}).get("ratio")
        if isinstance(ratio, float) and ratio == ratio:
            shown.append(f"{label} x{ratio:.2f}")
    if shown:
        rows.append(_tr("Body compared with the outfit's: {ratios}").format(ratios=", ".join(shown)))
    return "\n".join(rows)


class PortOutfitDialog(QDialog):
    def __init__(self, parent: QWidget | None, source_rig: str, target_rig: str, *,
                 analyse: Callable[[object], dict] | None = None, source_body: str = ""):
        super().__init__(parent)
        self.setObjectName("mesh_refit_port_outfit_dialog")
        self.setWindowTitle(self.tr("Cross-Body / Port Outfit"))
        self.settings: CrossBodySettings | None = None
        self.port_chosen = False
        self._source_rig, self._target_rig, self._source_body = source_rig, target_rig, source_body
        self._runner = RefitBackgroundRunner()
        layout = QVBoxLayout(self)
        intro = QLabel(self.tr(
            "This body belongs to {target}, the outfit to {source}. Porting matches the two skeletons, moves the "
            "outfit's body into the new proportions and fits the rest of the shape difference. Experimental: "
            "test the result in game.").format(target=rig_label(target_rig), source=rig_label(source_rig)), self)
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.summary = QLabel(self.tr("Comparing the skeletons..."), self)
        self.summary.setObjectName("mesh_refit_port_summary")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        form = QFormLayout()
        self.retarget = QComboBox(self)
        self.retarget.setObjectName("mesh_refit_port_retarget")
        self.retarget.addItem(self.tr("Hybrid Smart Retarget (keep the outfit's weights)"), "hybrid")
        self.retarget.addItem(self.tr("Full target-body weight transfer (skin-tight)"), "full")
        form.addRow(self.tr("Skin weights"), self.retarget)
        layout.addLayout(form)
        self.blend = QCheckBox(self.tr("Blend in the body's weights where the outfit touches the skin"), self)
        self.blend.setObjectName("mesh_refit_port_blend")
        self.strict = QCheckBox(self.tr("Refuse bones the body's skeleton lacks (recommended)"), self)
        self.strict.setObjectName("mesh_refit_port_strict")
        self.strict.setChecked(True)
        for box in (self.blend, self.strict):
            layout.addWidget(box)
        stages = QLabel(self.tr(
            "Fit then warps the outfit in two stages: to the body's proportions, bone by bone, and to the "
            "remaining shape difference of the surface."), self)
        stages.setWordWrap(True)
        layout.addWidget(stages)
        note = QLabel(self.tr(
            "Palettes are never extended: an influence on a bone the body lacks moves to its nearest matched "
            "ancestor. Rows keep at most 6 influences, 4 on cloth-simulated vertices, whose cloth data is kept."), self)
        note.setWordWrap(True)
        layout.addWidget(note)
        buttons = QDialogButtonBox(self)
        self.port_button = buttons.addButton(self.tr("Port outfit"), QDialogButtonBox.ButtonRole.AcceptRole)
        self.port_button.setObjectName("mesh_refit_port_accept")
        self.plain_button = QPushButton(self.tr("Fit without porting"), self)
        self.plain_button.setObjectName("mesh_refit_port_plain")
        buttons.addButton(self.plain_button, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        layout.addWidget(buttons)
        self.port_button.clicked.connect(self._port)
        self.plain_button.clicked.connect(self._plain)
        buttons.rejected.connect(self.reject)
        self.retarget.currentIndexChanged.connect(self._refresh)
        self._refresh()
        if analyse is not None:
            self._runner.start(lambda _log, stop: analyse(stop), self._show_summary, self.summary.setText)

    def _show_summary(self, summary) -> None:
        self.summary.setText(summary_text(dict(summary or {})))

    def _refresh(self, *_args) -> None:
        self.blend.setEnabled(self.retarget.currentData() == "hybrid")

    def chosen_settings(self) -> CrossBodySettings:
        return CrossBodySettings(
            self._source_rig, self._target_rig, retarget=str(self.retarget.currentData()),
            target_weight_blend=1.0 if self.blend.isChecked() and self.retarget.currentData() == "hybrid" else 0.0,
            strict_palette=self.strict.isChecked(), source_body=self._source_body)

    def _port(self) -> None:
        self.settings = self.chosen_settings()
        self.port_chosen = True
        self.accept()

    def _plain(self) -> None:
        self.settings = None
        self.port_chosen = False
        self.accept()

    def done(self, result: int) -> None:
        self._runner.invalidate()
        super().done(result)


def choose_port_outfit(parent, source_rig: str, target_rig: str, *, analyse=None) -> CrossBodySettings | None:
    """Port settings, None to fit without porting; raises when the load is cancelled."""
    dialog = PortOutfitDialog(parent, source_rig, target_rig, analyse=analyse)
    try:
        if dialog.exec() != QDialog.DialogCode.Accepted:
            raise ValueError("Body selection cancelled; loaded meshes are unchanged")
        return dialog.settings
    finally:
        dialog.deleteLater()


__all__ = ["PortOutfitDialog", "choose_port_outfit", "rig_label", "summary_text"]
