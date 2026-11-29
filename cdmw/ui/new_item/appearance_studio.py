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

from PySide6.QtCore import QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListView,
    QListWidget,
    QListWidgetItem,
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
    #: Shown: the owner should load the game's dye palettes (the dye index).
    palette_wanted = Signal()
    #: Hidden: a pending palette load is no longer needed by this widget.
    palette_released = Signal()

    def __init__(self, host_provider: Callable[[], object], parent: Optional[QWidget] = None) -> None:
        super().__init__("Test dyes (viewport only, experimental)", parent)
        self.setObjectName("new_item_dye_test_studio")
        self._host_provider = host_provider
        self._state = DyeTestState()
        self._suspended = False
        self._palettes = []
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
            button.setToolTip("This slot's test colour; click for a custom colour.")
            button.clicked.connect(lambda _checked=False, index=slot: self._pick(index))
            self.swatches.append(button)
            row.addWidget(button)
        layout.addLayout(row)
        palette = QFormLayout()
        self.slot = QComboBox()
        self.slot.setObjectName("new_item_dye_swatch_slot")
        for slot, channel in enumerate("RGB"):
            self.slot.addItem(f"{channel} · slot {slot}", slot)
        self.slot.setToolTip("The mask channel a picked swatch recolours.")
        palette.addRow("Apply to:", self.slot)
        self.groups = QComboBox()
        self.groups.setObjectName("new_item_dye_color_groups")
        self.groups.setToolTip("The game's DyeColorGroupInfo palettes once the dye index loads; curated swatches "
                               "when no game folder is set up.")
        self.groups.currentIndexChanged.connect(self._group_chosen)
        palette.addRow("Palette:", self.groups)
        layout.addLayout(palette)
        self.swatch_grid = QListWidget()
        self.swatch_grid.setObjectName("new_item_dye_swatch_grid")
        self.swatch_grid.setViewMode(QListView.ViewMode.IconMode)
        self.swatch_grid.setIconSize(QSize(18, 18))
        self.swatch_grid.setGridSize(QSize(64, 38))
        self.swatch_grid.setResizeMode(QListView.ResizeMode.Adjust)
        self.swatch_grid.setMovement(QListView.Movement.Static)
        self.swatch_grid.setMaximumHeight(110)
        self.swatch_grid.itemClicked.connect(self._swatch_clicked)
        layout.addWidget(self.swatch_grid)
        self.custom = QPushButton("Custom colour…")
        self.custom.setObjectName("new_item_dye_custom_colour")
        self.custom.setToolTip("Pick any colour for the chosen slot.")
        self.custom.clicked.connect(lambda: self._pick(int(self.slot.currentData() or 0)))
        layout.addWidget(self.custom)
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
        from cdmw.domain.new_item.appearance import dye_color_groups
        self.set_color_groups(dye_color_groups(None))

    @property
    def state(self) -> DyeTestState:
        return self._state

    def set_color_groups(self, groups) -> None:
        """``(label, swatches)`` palettes (see ``dye_color_groups``); the first is shown."""

        self._palettes = [(str(label), tuple(swatches)) for label, swatches in groups]
        self.groups.blockSignals(True)
        try:
            self.groups.clear()
            for label, swatches in self._palettes:
                self.groups.addItem(f"{label} · {len(swatches)}")
        finally:
            self.groups.blockSignals(False)
        self.groups.setCurrentIndex(0 if self._palettes else -1)
        self._group_chosen(self.groups.currentIndex())

    def pick_swatch(self, index: int) -> None:
        """Apply swatch ``index`` of the shown palette to the chosen slot."""

        item = self.swatch_grid.item(index)
        if item is not None:
            self._swatch_clicked(item)

    def set_swatch(self, slot: int, rgb) -> None:
        self._colours[slot] = tuple(float(channel) for channel in rgb)
        self._refresh_buttons()
        self._publish()

    def _pick(self, slot: int) -> None:
        colour = QColorDialog.getColor(QColor.fromRgbF(*self._colours[slot]), self, self.tr("Test dye"))
        if colour.isValid():
            self.set_swatch(slot, (colour.redF(), colour.greenF(), colour.blueF()))

    def _group_chosen(self, index: int) -> None:
        self.swatch_grid.clear()
        if not 0 <= index < len(self._palettes):
            return
        for rgb in self._palettes[index][1]:
            colour = QColor.fromRgbF(*rgb)
            pixmap = QPixmap(18, 18)
            pixmap.fill(colour)
            item = QListWidgetItem(QIcon(pixmap), colour.name())
            item.setData(Qt.ItemDataRole.UserRole, rgb)
            item.setToolTip(colour.name())
            self.swatch_grid.addItem(item)

    def _swatch_clicked(self, item) -> None:
        rgb = item.data(Qt.ItemDataRole.UserRole)
        if rgb is not None:
            self.set_swatch(int(self.slot.currentData() or 0), rgb)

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
        self.palette_wanted.emit()
        if self._suspended:
            self._suspended = False
            self._send(self._state)

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt API name
        super().hideEvent(event)
        self.palette_released.emit()
        # Leaving the Dyes tab (or the step) drops the test dyes and the highlight from
        # the viewport and restores its view; coming back shows them again.
        if not self._suspended and (self._state.enabled or self._state.highlight):
            self._suspended = True
            self._send(DyeTestState())


class AppearanceStudioCard(QGroupBox):
    """Finish presets, glow feedback, the texture map strip and 3D / Blender handoffs."""

    finish_chosen = Signal(object)
    part_selected = Signal(str)
    paint_requested = Signal()
    blender_requested = Signal()
    #: (MaterialTextureRow, file path): replace this part's map with the chosen file.
    replace_requested = Signal(object, str)
    #: MaterialTextureRow: put this part's map back on its source texture.
    reset_requested = Signal(object)
    #: The card became visible: its owner may load the strip's thumbnails.
    shown = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__("Material finish and maps (Experimental)", parent)
        self.setObjectName("new_item_appearance_studio")
        self.setCheckable(True)
        self.setChecked(False)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        self.body = QWidget()
        self.body.setVisible(False)
        outer.addWidget(self.body)
        self.toggled.connect(self._on_toggled)
        layout = QVBoxLayout(self.body)
        layout.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.part = QComboBox()
        self.part.setObjectName("new_item_finish_part")
        self.part.setToolTip("The material part that receives the selected finish preset.")
        self.part.currentIndexChanged.connect(self._part_changed)
        row.addWidget(self.part, 1)
        self.finish = QComboBox()
        self.finish.setObjectName("new_item_finish_preset")
        for identifier, (label, *_values) in FINISH_PRESETS.items():
            self.finish.addItem(label, identifier)
        row.addWidget(self.finish, 1)
        self.apply_finish = QPushButton("Apply to selected part")
        self.apply_finish.setObjectName("new_item_apply_finish")
        self.apply_finish.setToolTip("Sets the surface colour, roughness and metallic of the chosen part. "
                                     "A starting point; the game shader decides the final look.")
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
        self.maps.setIconSize(QSize(40, 40))
        self.maps.setMaximumHeight(180)
        self.maps.currentRowChanged.connect(self._map_selected)
        layout.addWidget(self.maps)
        map_buttons = QHBoxLayout()
        self.replace_map = QPushButton("Replace…")
        self.replace_map.setObjectName("new_item_texture_replace")
        self.replace_map.setToolTip("Use another texture for this part's map in the DMM export. Colour maps accept "
                                    "images (encoded as BC7); normal, material and mask maps need a DDS.")
        self.replace_map.clicked.connect(self._choose_replacement)
        map_buttons.addWidget(self.replace_map)
        self.reset_map = QPushButton("Reset")
        self.reset_map.setObjectName("new_item_texture_reset")
        self.reset_map.setToolTip("Use the source texture again for this part's map.")
        self.reset_map.clicked.connect(self._reset_selected)
        map_buttons.addWidget(self.reset_map)
        map_buttons.addStretch(1)
        layout.addLayout(map_buttons)
        self._rows: list = []
        self._overridden: set = set()
        buttons = QHBoxLayout()
        self.paint = QPushButton("Paint PBR / Masks in 3D (Experimental)…")
        self.paint.setObjectName("new_item_paint_pbr")
        self.paint.setToolTip(PAINT_PBR_HINT)
        self.paint.clicked.connect(self.paint_requested.emit)
        buttons.addWidget(self.paint)
        self.blender = QPushButton("Edit in Blender (Experimental)…")
        self.blender.setObjectName("new_item_edit_in_blender")
        self.blender.setToolTip(BLENDER_HINT)
        self.blender.clicked.connect(self.blender_requested.emit)
        buttons.addWidget(self.blender)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self.handoff_note = QLabel("")
        self.handoff_note.setObjectName("new_item_handoff_note")
        self.handoff_note.setWordWrap(True)
        self.handoff_note.setVisible(False)
        layout.addWidget(self.handoff_note)
        self.set_texture_slots(())

    def _on_toggled(self, checked: bool) -> None:
        self.body.setVisible(bool(checked))
        if checked:
            self.shown.emit()

    def _part_changed(self, _index: int) -> None:
        data = self.part.currentData()
        if data is not None:
            self.part_selected.emit(str(data))

    def set_parts(self, parts, current_part=None) -> None:
        """Populate available material parts as ``(label, name)`` and toggle finish controls."""

        entries = list(parts or ())
        with QSignalBlocker(self.part):
            self.part.clear()
            for name, label in entries:
                self.part.addItem(label, name)
            target_index = -1
            if current_part is not None:
                target_index = self.part.findData(current_part)
                if target_index < 0:
                    folded = str(current_part).casefold()
                    target_index = next(
                        (idx for idx in range(self.part.count())
                         if str(self.part.itemData(idx) or "").casefold() == folded),
                        -1,
                    )
            if target_index < 0 and self.part.count() > 0:
                target_index = 0
            self.part.setCurrentIndex(target_index)
        has_parts = bool(entries)
        self.finish.setEnabled(has_parts)
        self.part.setEnabled(has_parts)
        self.apply_finish.setEnabled(has_parts)

    def set_handoff_availability(self, enabled: bool, reason: str = "") -> None:
        enabled = bool(enabled)
        self.paint.setEnabled(enabled)
        self.blender.setEnabled(enabled)
        note = "" if enabled else str(reason or "").strip()
        self.handoff_note.setText(note)
        self.handoff_note.setVisible(bool(note))

    def set_glow(self, intensity: float, pulse_frequency: float = 0.0) -> None:
        self.glow.setText(glow_feedback(intensity, pulse_frequency))

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API name
        super().showEvent(event)
        if self.isChecked():
            self.shown.emit()

    def set_texture_rows(self, rows, overrides=()) -> None:
        """The model's texture maps per part (MaterialTextureRow) and the draft's overrides."""

        self._rows = list(rows)
        self._overridden = {(str(material).casefold(), parameter) for material, parameter, _digest in overrides}
        self.maps.clear()
        if not self._rows:
            self.maps.addItem("The model's texture maps are listed once its materials are prepared.")
            self._map_selected(-1)
            return
        from cdmw.domain.new_item.appearance import ROLE_LABELS

        for row in self._rows:
            role = ROLE_LABELS.get(row.parameter.strip("_").replace("Texture", "").casefold(), "") or row.parameter
            name = row.path.rsplit("/", 1)[-1]
            replaced = (row.material.casefold(), row.parameter) in self._overridden
            status = "replaced in the export (the viewport shows the source)" if replaced else "source"
            item = QListWidgetItem(f"{row.material} · {role} · {name} · {status}")
            item.setToolTip(row.path)
            self.maps.addItem(item)
        self.maps.setCurrentRow(0)

    def set_thumbnail(self, path: str, png: bytes) -> None:
        if not png:
            return
        pixmap = QPixmap()
        if not pixmap.loadFromData(bytes(png), "PNG"):
            return
        for index, row in enumerate(self._rows):
            if row.path == path and self.maps.item(index) is not None:
                self.maps.item(index).setIcon(QIcon(pixmap))

    def selected_row(self):
        index = self.maps.currentRow()
        return self._rows[index] if 0 <= index < len(self._rows) else None

    def _map_selected(self, _index: int) -> None:
        row = self.selected_row()
        self.replace_map.setEnabled(row is not None)
        self.reset_map.setEnabled(row is not None and (row.material.casefold(), row.parameter) in self._overridden)
        if row is not None and row.material:
            target = row.material.casefold()
            for idx in range(self.part.count()):
                data = self.part.itemData(idx)
                if data is not None and str(data).casefold() == target:
                    if self.part.currentIndex() != idx:
                        self.part.setCurrentIndex(idx)
                    else:
                        self.part_selected.emit(str(data))
                    break

    def _choose_replacement(self) -> None:
        from PySide6.QtWidgets import QFileDialog

        from cdmw.services.new_item_texture_overrides import COLOUR_PARAMETERS

        row = self.selected_row()
        if row is None:
            return
        pattern = (self.tr("Textures (*.dds *.png *.jpg *.jpeg *.tga)") if row.parameter in COLOUR_PARAMETERS
                   else self.tr("DDS textures (*.dds)"))
        path, _filter = QFileDialog.getOpenFileName(self, self.tr("Replace texture"), "", pattern)
        if path:
            self.replace_requested.emit(row, path)

    def _reset_selected(self) -> None:
        row = self.selected_row()
        if row is not None:
            self.reset_requested.emit(row)

    def set_texture_slots(self, slots) -> None:
        rows = texture_strip_rows(slots)
        self._rows = []
        self._map_selected(-1)
        self.maps.clear()
        if not rows:
            self.maps.addItem("The model's texture maps are listed once its materials are prepared.")
            return
        for row in rows:
            badge = f" · {row.conversion}" if row.conversion else ""
            self.maps.addItem(f"{row.part} · {row.role} · {row.path}{badge} · {row.status}")


__all__ = ["AppearanceStudioCard", "BLENDER_HINT", "DyeTestStudio", "PAINT_DYE_HINT", "PAINT_PBR_HINT"]
