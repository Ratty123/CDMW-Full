"""Step 3 Dyes and Appearance additions: test dye swatches, the mask channel highlight,
material finish presets, glow feedback, the texture map strip and the 3D paint /
Blender handoffs.

Synchronous UI only. Test dyes and the highlight go to the resident preview through
the host's ``set_dye_display``; they never enter the draft or an exported texture.
#8c 3D painting (PBR and Dye / Layer Mask) and Blender Bridge both run in Mesh Editor,
so the handoffs open the model there through the panel's existing request and say
which tool to pick.
"""

from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from cdmw.domain.new_item.appearance import (
    FINISH_PRESETS,
    HIGHLIGHTS,
    DyeTestState,
    finish_edit,
    glow_feedback,
    texture_strip_rows,
)

PAINT_DYE_HINT = "Opening Mesh Editor: choose 3D PBR Paint, then Dye / Layer Mask (RGBA), to paint the dye mask."
PAINT_PBR_HINT = "Opening Mesh Editor: choose 3D PBR Paint to paint base colour, material or mask maps."
BLENDER_HINT = "Opening Mesh Editor: use Edit in Blender there; the model returns with its weights kept."


class DyeTestStudio(QGroupBox):
    """Viewport-only test dyes per mask channel, the RGB highlight and the 3D mask handoff."""

    state_changed = Signal(object)
    #: The author asked to paint the dye mask in 3D (#8c).
    paint_requested = Signal()

    def __init__(self, host_provider: Callable[[], object], parent: Optional[QWidget] = None) -> None:
        super().__init__("Test dyes (viewport only)", parent)
        self.setObjectName("new_item_dye_test_studio")
        self._host_provider = host_provider
        self._state = DyeTestState()
        self._suspended = False
        self._colours = [(0.8, 0.1, 0.1), (0.1, 0.6, 0.2), (0.15, 0.3, 0.9)]
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        self.enabled = QCheckBox("Preview test dyes on the model")
        self.enabled.setObjectName("new_item_dye_test_enabled")
        self.enabled.setToolTip("Recolours each mask channel's region in the viewport only. Exported textures, "
                                "drafts and packages never contain these colours.")
        self.enabled.toggled.connect(self._publish)
        layout.addWidget(self.enabled)
        row = QHBoxLayout()
        self.swatches = []
        for slot, channel in enumerate("RGB"):
            button = QPushButton(f"{channel} · slot {slot}")
            button.setObjectName(f"new_item_dye_swatch_{slot}")
            button.clicked.connect(lambda _checked=False, index=slot: self._pick(index))
            self.swatches.append(button)
            row.addWidget(button)
        layout.addLayout(row)
        self.groups = QComboBox()
        self.groups.setObjectName("new_item_dye_color_groups")
        self.groups.setToolTip("Game DyeColorGroup swatches, when the dye index carries them.")
        self.groups.activated.connect(self._group_chosen)
        self.groups.setVisible(False)
        layout.addWidget(self.groups)
        form = QFormLayout()
        self.highlight = QComboBox()
        self.highlight.setObjectName("new_item_dye_mask_highlight")
        for value, label in HIGHLIGHTS:
            self.highlight.addItem(label, value)
        self.highlight.setToolTip("Shows which regions map to slots 0/1/2. Choosing a channel switches the "
                                  "viewport to the Layer Mask view; Off restores the previous view.")
        self.highlight.currentIndexChanged.connect(self._publish)
        form.addRow("Mask channels:", self.highlight)
        layout.addLayout(form)
        self.paint = QPushButton("Paint Dye Mask in 3D…")
        self.paint.setObjectName("new_item_paint_dye_mask")
        self.paint.setToolTip(PAINT_DYE_HINT)
        self.paint.clicked.connect(self.paint_requested.emit)
        layout.addWidget(self.paint)
        self._refresh_buttons()

    @property
    def state(self) -> DyeTestState:
        return self._state

    def set_color_groups(self, groups) -> None:
        self.groups.clear()
        for label, rgb in groups:
            self.groups.addItem(label, rgb)
        self.groups.setVisible(bool(groups))

    def set_swatch(self, slot: int, rgb) -> None:
        self._colours[slot] = tuple(float(channel) for channel in rgb)
        self._refresh_buttons()
        self._publish()

    def _pick(self, slot: int) -> None:
        colour = QColorDialog.getColor(QColor.fromRgbF(*self._colours[slot]), self, self.tr("Test dye"))
        if colour.isValid():
            self.set_swatch(slot, (colour.redF(), colour.greenF(), colour.blueF()))

    def _group_chosen(self, index: int) -> None:
        rgb = self.groups.itemData(index)
        if rgb is not None:
            # Fill the first slot; the author picks others explicitly.
            self.set_swatch(0, rgb)

    def _refresh_buttons(self) -> None:
        for button, rgb in zip(self.swatches, self._colours):
            colour = QColor.fromRgbF(*rgb)
            button.setStyleSheet(f"QPushButton {{ border-left: 12px solid {colour.name()}; }}")

    def _publish(self, *_args) -> None:
        self._state = DyeTestState(self.enabled.isChecked(), tuple(self._colours), int(self.highlight.currentData() or 0))
        self._send(self._state)
        self.state_changed.emit(self._state)

    def _send(self, state: DyeTestState) -> None:
        host = self._host_provider()
        setter = getattr(host, "set_dye_display", None) if host is not None else None
        if callable(setter):
            setter(state)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API name
        super().showEvent(event)
        if self._suspended:
            self._suspended = False
            self._send(self._state)

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt API name
        super().hideEvent(event)
        # Leaving the Dyes tab (or the step) drops the test dyes and the highlight from
        # the viewport and restores its view; coming back shows them again.
        if not self._suspended and (self._state.enabled or self._state.highlight):
            self._suspended = True
            self._send(DyeTestState())


class AppearanceStudioCard(QGroupBox):
    """Finish presets, glow feedback, the texture map strip and 3D / Blender handoffs."""

    finish_chosen = Signal(object)
    paint_requested = Signal()
    blender_requested = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__("Material finish and maps", parent)
        self.setObjectName("new_item_appearance_studio")
        self.setCheckable(True)
        self.setChecked(True)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        self.body = QWidget()
        outer.addWidget(self.body)
        self.toggled.connect(self.body.setVisible)
        layout = QVBoxLayout(self.body)
        layout.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.finish = QComboBox()
        self.finish.setObjectName("new_item_finish_preset")
        for identifier, (label, *_values) in FINISH_PRESETS.items():
            self.finish.addItem(label, identifier)
        row.addWidget(self.finish, 1)
        self.apply_finish = QPushButton("Apply to selected part")
        self.apply_finish.setObjectName("new_item_apply_finish")
        self.apply_finish.setToolTip("Sets the surface colour, roughness and metallic of the part chosen under "
                                     "Surface. A starting point; the game shader decides the final look.")
        self.apply_finish.clicked.connect(lambda: self.finish_chosen.emit(finish_edit(str(self.finish.currentData()))))
        row.addWidget(self.apply_finish)
        layout.addLayout(row)
        self.glow = QLabel(glow_feedback(0.0))
        self.glow.setObjectName("new_item_glow_feedback")
        self.glow.setWordWrap(True)
        layout.addWidget(self.glow)
        layout.addWidget(QLabel("Texture maps per part:"))
        self.maps = QListWidget()
        self.maps.setObjectName("new_item_texture_strip")
        self.maps.setMaximumHeight(120)
        layout.addWidget(self.maps)
        buttons = QHBoxLayout()
        self.paint = QPushButton("Paint PBR / Masks in 3D…")
        self.paint.setObjectName("new_item_paint_pbr")
        self.paint.setToolTip(PAINT_PBR_HINT)
        self.paint.clicked.connect(self.paint_requested.emit)
        buttons.addWidget(self.paint)
        self.blender = QPushButton("Edit in Blender…")
        self.blender.setObjectName("new_item_edit_in_blender")
        self.blender.setToolTip(BLENDER_HINT)
        self.blender.clicked.connect(self.blender_requested.emit)
        buttons.addWidget(self.blender)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self.set_texture_slots(())

    def set_glow(self, intensity: float, pulse_frequency: float = 0.0) -> None:
        self.glow.setText(glow_feedback(intensity, pulse_frequency))

    def set_texture_slots(self, slots) -> None:
        rows = texture_strip_rows(slots)
        self.maps.clear()
        if not rows:
            self.maps.addItem("The model's texture maps are listed once its materials are prepared.")
            return
        for row in rows:
            badge = f" · {row.conversion}" if row.conversion else ""
            self.maps.addItem(f"{row.part} · {row.role} · {row.path}{badge} · {row.status}")


__all__ = ["AppearanceStudioCard", "BLENDER_HINT", "DyeTestStudio", "PAINT_DYE_HINT", "PAINT_PBR_HINT"]
