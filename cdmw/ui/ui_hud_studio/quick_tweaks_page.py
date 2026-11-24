"""Guided HUD Quick-Tweaks: per-block hide/opacity/scale/offset, text and safe-zone controls.

Every control writes plain CSS deltas into the studio's recipe through
`cdmw.domain.ui_hud.quick_tweaks`; the edits show on the All Edits page like any other.
"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from cdmw.domain.ui_hud.quick_tweaks import (
    ANCHORS,
    FONT_FAMILIES,
    FONT_FILE,
    SAFE_ZONE_CHOICES,
    TWEAK_TARGETS,
    TextTweak,
    TweakState,
    managed_keys,
    safe_zone_edits,
    safe_zone_keys,
    text_colours,
    text_edits,
    text_keys,
    tweak_edits,
)


class _TargetRow:
    def __init__(self, page: "QuickTweaksPage", grid: QGridLayout, row: int, target) -> None:
        self.page = page
        self.target = target
        label = QLabel(target.label)
        label.setToolTip(f"{target.selector} in {target.file}")
        self.hidden = QCheckBox("Hide")
        self.hidden.setObjectName(f"uiHudTweak_{target.id}_hidden")
        self.opacity = QSpinBox()
        self.opacity.setObjectName(f"uiHudTweak_{target.id}_opacity")
        self.opacity.setRange(0, 100)
        self.opacity.setSuffix(" %")
        self.opacity.setValue(100)
        self.scale = QSpinBox()
        self.scale.setObjectName(f"uiHudTweak_{target.id}_scale")
        self.scale.setRange(10, 400)
        self.scale.setSuffix(" %")
        self.scale.setValue(100)
        self.dx = QSpinBox()
        self.dx.setObjectName(f"uiHudTweak_{target.id}_dx")
        self.dx.setRange(-4000, 4000)
        self.dx.setSuffix(" px")
        self.dy = QSpinBox()
        self.dy.setObjectName(f"uiHudTweak_{target.id}_dy")
        self.dy.setRange(-4000, 4000)
        self.dy.setSuffix(" px")
        self.anchor = QComboBox()
        self.anchor.setObjectName(f"uiHudTweak_{target.id}_anchor")
        self.anchor.addItem("Anchor as shipped", "")
        for key in ANCHORS:
            self.anchor.addItem(key.replace("-", " ").replace("bot", "bottom").replace("mid", "middle"), key)
        for column, widget in enumerate((label, self.hidden, self.opacity, self.scale, self.dx, self.dy, self.anchor)):
            grid.addWidget(widget, row, column)
        for widget in (self.opacity, self.scale, self.dx, self.dy):
            widget.valueChanged.connect(self.changed)
        self.hidden.toggled.connect(self.changed)
        self.anchor.currentIndexChanged.connect(self.changed)

    def state(self) -> TweakState:
        return TweakState(self.hidden.isChecked(), self.opacity.value() / 100.0, self.scale.value() / 100.0,
                          self.dx.value(), self.dy.value(), str(self.anchor.currentData() or ""))

    def show_state(self, state: TweakState) -> None:
        widgets = (self.hidden, self.opacity, self.scale, self.dx, self.dy, self.anchor)
        for widget in widgets:
            widget.blockSignals(True)
        try:
            self.hidden.setChecked(state.hidden)
            self.opacity.setValue(round(state.opacity * 100))
            self.scale.setValue(round(state.scale * 100))
            self.dx.setValue(state.dx)
            self.dy.setValue(state.dy)
            index = self.anchor.findData(state.anchor)
            self.anchor.setCurrentIndex(max(0, index))
        finally:
            for widget in widgets:
                widget.blockSignals(False)

    def changed(self, *_args) -> None:
        self.page.apply_target(self)


class QuickTweaksPage(QWidget):
    def __init__(self, studio) -> None:
        super().__init__()
        self.setObjectName("uiHudQuickTweaksPage")
        self.studio = studio
        outer = QVBoxLayout(self)
        note = QLabel("Each control becomes ordinary stylesheet edits on the shipped HUD rules. "
                      "These edits are experimental and untested in game; the HUD Canvas shows an approximate "
                      "layout only.")
        note.setWordWrap(True)
        outer.addWidget(note)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        column = QVBoxLayout(body)
        blocks = QGroupBox("HUD blocks")
        grid = QGridLayout(blocks)
        for index, heading in enumerate(("Block", "", "Opacity", "Scale", "Move right", "Move down", "Scale anchor")):
            grid.addWidget(QLabel(heading), 0, index)
        self.rows = {target.id: _TargetRow(self, grid, number + 1, target) for number, target in enumerate(TWEAK_TARGETS)}
        column.addWidget(blocks)

        text = QGroupBox("Text (all shared font classes in cdcommon_font.css)")
        form = QFormLayout(text)
        self.text_scale = QSpinBox()
        self.text_scale.setObjectName("uiHudTextScale")
        self.text_scale.setRange(50, 200)
        self.text_scale.setSuffix(" %")
        self.text_scale.setValue(100)
        form.addRow("Font size", self.text_scale)
        self.colour_from = QComboBox()
        self.colour_from.setObjectName("uiHudColourFrom")
        self.colour_from.addItem("Keep colours", "")
        form.addRow("Recolour text that is", self.colour_from)
        self.colour_to = QLineEdit()
        self.colour_to.setObjectName("uiHudColourTo")
        self.colour_to.setPlaceholderText("#rrggbb")
        form.addRow("to", self.colour_to)
        self.family = QComboBox()
        self.family.setObjectName("uiHudFontFamily")
        self.family.addItem("Basefont (as shipped)", "")
        for family in FONT_FAMILIES[1:]:
            self.family.addItem(family, family)
        form.addRow("Font family", self.family)
        column.addWidget(text)
        self.text_scale.valueChanged.connect(self.apply_text)
        self.colour_from.currentIndexChanged.connect(self.apply_text)
        self.colour_to.editingFinished.connect(self.apply_text)
        self.family.currentIndexChanged.connect(self.apply_text)

        zone = QGroupBox("Ultrawide safe zone (gamecommon.css)")
        zone_form = QFormLayout(zone)
        self.safe_zone = QComboBox()
        self.safe_zone.setObjectName("uiHudSafeZone")
        for key, label, _width in SAFE_ZONE_CHOICES:
            self.safe_zone.addItem(label, key)
        self.safe_zone.currentIndexChanged.connect(self.apply_safe_zone)
        zone_form.addRow("HUD width", self.safe_zone)
        column.addWidget(zone)
        reset = QPushButton("Reset every Quick-Tweak")
        reset.setObjectName("uiHudResetTweaks")
        reset.clicked.connect(self.reset_all)
        column.addWidget(reset)
        column.addStretch(1)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)
        self.message = QLabel("")
        self.message.setWordWrap(True)
        outer.addWidget(self.message)
        self.on_recipe_replaced()
        # The HUD Canvas writes the same tweak states; keep the controls showing them.
        studio.recipe_changed.connect(self.on_recipe_replaced)

    # --- studio hooks -------------------------------------------------------------

    def on_index_ready(self) -> None:
        document = self.studio.document(FONT_FILE)
        current = self.colour_from.currentData()
        self.colour_from.blockSignals(True)
        self.colour_from.clear()
        self.colour_from.addItem("Keep colours", "")
        for colour in text_colours(document):
            self.colour_from.addItem(colour, colour)
        self.colour_from.setCurrentIndex(max(0, self.colour_from.findData(current)))
        self.colour_from.blockSignals(False)
        self.on_recipe_replaced()

    def on_recipe_replaced(self) -> None:
        tweaks = self.studio.recipe.tweaks
        for target_id, row in self.rows.items():
            row.show_state(TweakState.from_data(tweaks.get(target_id, {})))
        text = TextTweak.from_data(tweaks.get("text", {}))
        for widget in (self.text_scale, self.colour_from, self.colour_to, self.family, self.safe_zone):
            widget.blockSignals(True)
        try:
            self.text_scale.setValue(round(text.scale * 100))
            self.colour_from.setCurrentIndex(max(0, self.colour_from.findData(text.colour_from)))
            self.colour_to.setText(text.colour_to)
            self.family.setCurrentIndex(max(0, self.family.findData(text.family)))
            choice = str(tweaks.get("safe_zone", {}).get("choice", "shipped"))
            self.safe_zone.setCurrentIndex(max(0, self.safe_zone.findData(choice)))
        finally:
            for widget in (self.text_scale, self.colour_from, self.colour_to, self.family, self.safe_zone):
                widget.blockSignals(False)

    # --- applying --------------------------------------------------------------------

    def _ready(self) -> bool:
        if self.studio.index is None:
            self.message.setText("Wait until the game's UI files are read; the change was not applied yet.")
            return False
        self.message.setText("")
        return True

    def apply_target(self, row: _TargetRow) -> None:
        if not self._ready():
            return
        state = row.state()
        document = self.studio.document(row.target.file)
        if document is None:
            self.message.setText(f"{row.target.file} is not in the game files; {row.target.label} cannot be tweaked.")
            return
        if document.find(row.target.path) is None:
            self.message.setText(f"{row.target.selector} is no longer in {row.target.file}; a new rule is added.")
        edits = tweak_edits(row.target, state, document)
        self.studio.replace_css(managed_keys(row.target), edits, tweak_key=row.target.id, coalesce=True,
                                tweak_data=None if state.is_default else state.to_data())

    def text_state(self) -> TextTweak:
        colour_from = str(self.colour_from.currentData() or "")
        return TextTweak(self.text_scale.value() / 100.0, colour_from,
                         self.colour_to.text().strip() if colour_from else "", str(self.family.currentData() or ""))

    def apply_text(self, *_args) -> None:
        if not self._ready():
            return
        document = self.studio.document(FONT_FILE)
        tweak = self.text_state()
        try:
            edits = text_edits(tweak, document)
        except ValueError as exc:
            self.message.setText(str(exc))
            return
        self.studio.replace_css(text_keys(document), edits, tweak_key="text", coalesce=True,
                                tweak_data=None if tweak.is_default else tweak.to_data())

    def apply_safe_zone(self, *_args) -> None:
        if not self._ready():
            return
        choice = str(self.safe_zone.currentData() or "shipped")
        self.studio.replace_css(safe_zone_keys(), safe_zone_edits(choice), tweak_key="safe_zone", coalesce=True,
                                tweak_data=None if choice == "shipped" else {"choice": choice})

    def reset_all(self) -> None:
        keys = set()
        for target_id, row in self.rows.items():
            keys |= managed_keys(row.target)
        keys |= text_keys(self.studio.document(FONT_FILE)) | safe_zone_keys()
        self.studio.replace_css(keys, [])
        from dataclasses import replace as _replace

        self.studio.update_recipe(_replace(self.studio.recipe, tweaks={}))
        self.on_recipe_replaced()
