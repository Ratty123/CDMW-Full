"""Guided Step 5 presentation for the resident effect placement viewport."""

from __future__ import annotations

import math
from typing import Optional, Tuple

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from cdmw.ui.new_item.effect_placement_dialog_support import (
    BACKDROP_BLACK,
    BACKDROP_DARK,
    BACKDROP_GREY,
    remembered_backdrop,
)
from cdmw.ui.advanced_tabs import AdvancedTabs
from cdmw.ui.mesh_editor.icons import mesh_editor_action_icon
from cdmw.ui.wrapping_layout import WrappingLayout

Vec3 = Tuple[float, float, float]


class EffectPlacementGuidedMixin:
    """Rearrange the compatibility controls into the approved resident workspace."""

    def _build_guided_presentation(self, root: QVBoxLayout) -> None:
        while root.count():
            root.takeAt(0)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        splitter.setObjectName("effect_placement_splitter")
        splitter.setChildrenCollapsible(False)
        self.preview_splitter = splitter
        splitter.addWidget(self._guided_viewport_panel(splitter))
        inspector = self._guided_inspector_panel(splitter)
        inspector.setProperty("paneWidth", 380)
        splitter.addWidget(inspector)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 0)
        splitter.setSizes([650, 380])
        root.addWidget(splitter, 1)
        self._hide_compatibility_controls()

    def _guided_viewport_panel(self, parent: QWidget) -> QWidget:
        viewport = QWidget(parent)
        viewport.setObjectName("effect_viewport_panel")
        viewport.setMinimumWidth(480)
        layout = QVBoxLayout(viewport)
        layout.setContentsMargins(8, 8, 0, 8)
        layout.setSpacing(4)

        toolbar_panel = QWidget(viewport)
        toolbar_panel.setObjectName("effect_toolbar")
        toolbar_policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        toolbar_policy.setHeightForWidth(True)
        toolbar_panel.setSizePolicy(toolbar_policy)
        toolbar = WrappingLayout(toolbar_panel)
        toolbar.setContentsMargins(0, 0, 4, 0)
        toolbar.setSpacing(4)
        self._ensure_guided_view_buttons()
        self.view_buttons[-1].setVisible(False)
        self.frame_button = QPushButton("Frame")
        self.frame_button.setToolTip("Frame the item and the visible effect bounds without changing placement.")
        self.frame_button.clicked.connect(self._frame_subject)
        self._guided_toolbar_buttons = (
            self.move_button,
            self.rotate_button,
            self.scale_button,
            *self.view_buttons[:3],
            self.frame_button,
        )
        toolbar_keys = (
            "transform_move",
            "transform_rotate",
            "transform_scale",
            "view_front",
            "view_side",
            "view_top",
            "frame",
            "pause",
        )
        for button, key in zip((*self._guided_toolbar_buttons, self.pause_button), toolbar_keys):
            button.setIcon(mesh_editor_action_icon(key, self.palette()))
            button.setProperty("effectToolbarButton", True)
            button.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
            button.setIconSize(QSize(14, 14))
            if button is not self.pause_button:
                toolbar.addWidget(button)
        toolbar.addWidget(self.gizmo_visible)
        self.guided_toolbar_panel = toolbar_panel
        self.guided_toolbar_layout = toolbar
        self._guided_toolbar_columns = len(self._guided_toolbar_buttons)
        self._set_viewport_controls_available(self.host is not None)
        layout.addWidget(toolbar_panel)
        from cdmw.ui.new_item.effect_playback import EffectPlaybackControls
        self.playback_controls = EffectPlaybackControls(self)
        # Playing the effect is one row of its own under the view, as on a video player.
        self.playback_panel = QWidget(viewport)
        self.playback_panel.setObjectName("effect_playback_bar")
        playback_policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        playback_policy.setHeightForWidth(True)
        self.playback_panel.setSizePolicy(playback_policy)
        playback = WrappingLayout(self.playback_panel)
        playback.setContentsMargins(0, 0, 4, 0)
        playback.setSpacing(4)
        playback.addWidget(self.pause_button)
        for control in self.playback_controls._controls:
            control.setEnabled(self.playback_controls.isEnabled())
            playback.addWidget(control)
        self.playback_controls.hide()
        self.surface_spawn_banner = QFrame(viewport)
        self.surface_spawn_banner.setObjectName("effect_surface_spawn_banner")
        banner_layout = QHBoxLayout(self.surface_spawn_banner)
        banner_layout.setContentsMargins(0, 2, 6, 2)
        banner_layout.setSpacing(6)
        self.surface_spawn_label = QLabel("")
        self.surface_spawn_label.setObjectName("effect_surface_spawn_label")
        self.surface_spawn_label.setWordWrap(True)
        # Keep the same left inset as the camera hint and bottom status line so glyphs stay clear of the pane's clip edge.
        self.surface_spawn_label.setContentsMargins(6, 2, 6, 2)
        banner_layout.addWidget(self.surface_spawn_label, 1)
        self.surface_test_shell_button = QPushButton("Use Test Shell")
        self.surface_test_shell_button.setObjectName("effect_use_test_shell")
        self.surface_test_shell_button.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.surface_test_shell_button.setToolTip(
            "Switch the preview Surface to synthetic Test Shells sized for each surface emitter (preview only)."
        )
        self.surface_test_shell_button.clicked.connect(lambda: self.playback_controls.select_surface_target(3))
        banner_layout.addWidget(self.surface_test_shell_button)
        self.spawn_guides_button = QPushButton("Spawn shells")
        self.spawn_guides_button.setObjectName("effect_toggle_spawn_guides")
        self.spawn_guides_button.setCheckable(True)
        self.spawn_guides_button.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.spawn_guides_button.setToolTip(
            "Show or hide 3D inner/outer radius guide rings for surface-spawning emitters (preview only)."
        )
        self.spawn_guides_button.toggled.connect(self.spawn_guides_toggled.emit)
        banner_layout.addWidget(self.spawn_guides_button)
        self.surface_spawn_banner.setVisible(False)
        layout.addWidget(self.surface_spawn_banner)
        if self.host is not None:
            self.host.setMinimumSize(480, 360)
            layout.addWidget(self.host, 1)
        elif self.viewport_missing is not None:
            layout.addWidget(self.viewport_missing, 1)
        layout.addWidget(self.playback_panel)
        self.status.setObjectName("effect_workspace_status")
        # The viewport's camera hint insets its text by these; the status line
        # under it keeps the same edge rather than starting on the pane's border.
        self.status.setContentsMargins(6, 4, 6, 4)
        layout.addWidget(self.status)
        return viewport

    def _ensure_guided_view_buttons(self) -> None:
        if self.view_buttons:
            return
        for index, title in enumerate(("Front", "Side", "Top", "Angled")):
            yaw, pitch = self._standing_view_angles[index]
            button = QPushButton(title)
            button.setCheckable(True)
            self.view_group.addButton(button)
            button.clicked.connect(lambda _checked=False, y=yaw, p=pitch: self._look_from(y, p))
            self.view_buttons.append(button)
        self.view_buttons[0].setChecked(True)

    def _set_viewport_controls_available(self, available: bool) -> None:
        playback = getattr(self, "playback_controls", None)
        controls = (
            self.move_button,
            self.rotate_button,
            self.scale_button,
            *self.view_buttons,
            self.frame_button,
            self.pause_button,
            self.show_particles,
            self.show_reach,
            self.backdrop_choice,
            self.show_character,
            self.gizmo_visible,
        )
        for button in controls:
            button.setEnabled(bool(available))
        if playback is not None:
            can_control = bool(available) and callable(getattr(self.host, "set_effect_preview_controls", None))
            playback.setEnabled(can_control)
            for control in playback._controls:
                control.setEnabled(can_control)

    def _guided_inspector_panel(self, parent: QWidget) -> QWidget:
        panel = QWidget(parent)
        panel.setMinimumWidth(max(380, self.fontMetrics().height() * 22))
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(0, 0, 0, 0)
        panel_layout.setSpacing(0)
        # Layers, emitters and the stage are for tuning an effect: they open on request.
        self.inspector_tabs = AdvancedTabs(panel, tooltip="Layers, emitters and the preview stage.")
        self.inspector_tabs.setObjectName("effect_recipe_tabs")
        panel_layout.addWidget(self.inspector_tabs, 1)
        inspector = QWidget()
        inspector.setObjectName("effect_inspector")
        layout = QVBoxLayout(inspector)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        self.inspector_widget = inspector
        self._add_inspector_tab(inspector, self.tr("Placement"), "effect_inspector_scroll")

        self.placement_toggle = QToolButton()
        self.placement_toggle.setObjectName("effect_inspector_heading")
        self.placement_toggle.setText("Placement")
        self.placement_toggle.setCheckable(True)
        self.placement_toggle.setAutoRaise(True)
        self.placement_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        layout.addWidget(self.placement_toggle)
        self.placement_controls = QWidget()
        transform_layout = QVBoxLayout(self.placement_controls)
        transform_layout.setContentsMargins(0, 0, 0, 0)
        self._add_guided_transform_controls(transform_layout)
        layout.addWidget(self.placement_controls)
        self.placement_toggle.toggled.connect(self.placement_controls.setVisible)
        self.placement_toggle.toggled.connect(
            lambda expanded: self.placement_toggle.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
        )
        self.placement_toggle.setChecked(True)
        self.preview_options_toggle = QToolButton()
        self.preview_options_toggle.setText("Preview options")
        self.preview_options_toggle.setCheckable(True)
        self.preview_options_toggle.setAutoRaise(True)
        self.preview_options_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.preview_options_toggle.setArrowType(Qt.ArrowType.RightArrow)
        layout.addWidget(self.preview_options_toggle)
        self.preview_options = QWidget()
        preview_layout = QVBoxLayout(self.preview_options)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        self._add_guided_scene_controls(preview_layout)
        layout.addWidget(self.preview_options)
        self.preview_options_toggle.toggled.connect(self.preview_options.setVisible)
        self.preview_options_toggle.toggled.connect(
            lambda expanded: self.preview_options_toggle.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
        )
        self.preview_options_toggle.setChecked(True)
        layout.addStretch(1)
        look = QWidget()
        look_layout = QVBoxLayout(look)
        look_layout.setContentsMargins(8, 8, 8, 8)
        look_layout.setSpacing(6)
        self._add_guided_look_controls(look_layout)
        look_layout.addStretch(1)
        self._add_inspector_tab(look, self.tr("Look"))
        action_bar = QWidget(panel)
        action_bar.setObjectName("effect_action_bar")
        actions = QVBoxLayout(action_bar)
        actions.setContentsMargins(8, 8, 8, 8)
        self.staging_state = QLabel("No unapplied changes")
        self.staging_state.setObjectName("effect_staging_state")
        actions.addWidget(self.staging_state)
        buttons = QHBoxLayout()
        self.discard_button = QPushButton("Discard")
        self.discard_button.setToolTip("Return to the effect and placement last applied to this item.")
        self.discard_button.setEnabled(False)
        buttons.addWidget(self.discard_button)
        self.apply_button.setProperty("newItemPrimary", True)
        self.apply_button.setMinimumHeight(36)
        buttons.addWidget(self.apply_button, 1)
        actions.addLayout(buttons)
        panel_layout.addWidget(action_bar)
        return panel

    ADVANCED_TABS = frozenset({"Layers", "Emitters", "Stage"})

    def _add_inspector_tab(self, widget: QWidget, title: str, name: str = "") -> None:
        scroll = QScrollArea()
        scroll.setObjectName(name)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(widget)
        if title in self.ADVANCED_TABS:
            self.inspector_tabs.add_advanced_tab(scroll, title)
        else:
            self.inspector_tabs.addTab(scroll, title)

    @staticmethod
    def _add_guided_section_heading(layout: QVBoxLayout, title: str) -> None:
        label = QLabel(title)
        label.setObjectName("effect_section_heading")
        layout.addWidget(label)

    def _add_guided_transform_controls(self, layout: QVBoxLayout) -> None:
        # Names in one column, values in three: every line of the panel stands on the same edges.
        grid = self._guided_grid(layout)
        grid.addWidget(QLabel("Scale"), 0, 0)
        self.scale_spin.setMinimumWidth(56)
        grid.addWidget(self.scale_spin, 0, 1)
        self._add_guided_axis_row(grid, 1, "Position", self.offset_spins)
        self._add_guided_axis_row(grid, 2, "Rotation", self.rotation_spins)
        grid.addWidget(QLabel("Anchor"), 3, 0)
        self.anchor_choice = QComboBox()
        self.anchor_choice.addItem("Origin", "origin")
        self.anchor_choice.addItem("Center", "center")
        self.anchor_choice.addItem("End", "end")
        self.anchor_choice.currentIndexChanged.connect(self._guided_anchor_changed)
        self.anchor_choice.activated.connect(self._guided_anchor_changed)
        grid.addWidget(self.anchor_choice, 3, 1, 1, 3)
        self.anchor_choice.setToolTip("Sets the effect's reference point.")

    @staticmethod
    def _guided_grid(layout: QVBoxLayout) -> QGridLayout:
        grid = QGridLayout()
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(4)
        for column in (1, 2, 3):
            grid.setColumnStretch(column, 1)
        layout.addLayout(grid)
        return grid

    @staticmethod
    def _add_guided_axis_row(grid: QGridLayout, row: int, title: str, spins) -> None:
        caption = QLabel(title)
        caption.setToolTip(title)
        caption.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        grid.addWidget(caption, row, 0)
        for column, (prefix, spin) in enumerate(zip(("X: ", "Y: ", "Z: "), spins), start=1):
            spin.setPrefix(prefix)
            spin.setAccessibleName(f"{title} {prefix[0]}")
            spin.setMinimumWidth(56)
            spin.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            grid.addWidget(spin, row, column)

    def _add_guided_scene_controls(self, layout: QVBoxLayout) -> None:
        self.show_particles.setText("Show effect")
        layout.addWidget(self.show_particles)
        self.show_reach.setText("Show bounds")
        layout.addWidget(self.show_reach)
        grid = self._guided_grid(layout)
        grid.addWidget(QLabel("Fit to item"), 0, 0)
        self.fit_button.setText("Fit")
        self.fit_button.setMinimumWidth(56)
        grid.addWidget(self.fit_button, 0, 1)

        grid.addWidget(QLabel("Backdrop"), 1, 0)
        remembered = remembered_backdrop()
        self.backdrop_choice.blockSignals(True)
        self.backdrop_choice.clear()
        self.backdrop_choice.addItem("Neutral", BACKDROP_GREY)
        self.backdrop_choice.addItem("Dark", BACKDROP_DARK)
        self.backdrop_choice.addItem("Black", BACKDROP_BLACK)
        for index in range(self.backdrop_choice.count()):
            if str(self.backdrop_choice.itemData(index)).casefold() == remembered.casefold():
                self.backdrop_choice.setCurrentIndex(index)
                break
        self.backdrop_choice.blockSignals(False)
        grid.addWidget(self.backdrop_choice, 1, 1, 1, 3)
        self.show_character.setText("Character")
        grid.addWidget(self.show_character, 2, 0)
        if self._character_fit_control is not None:
            grid.addWidget(self._character_fit_control, 2, 1, 1, 3)

    def _add_guided_look_controls(self, layout: QVBoxLayout) -> None:
        self.colour_as_shipped = QCheckBox("Colour as shipped")
        self.colour_as_shipped.setChecked(self.color is None)
        self.colour_as_shipped.toggled.connect(self._guided_colour_mode_changed)
        layout.addWidget(self.colour_as_shipped)
        self.guided_colour_button = QPushButton("Choose colour…")
        self.guided_colour_button.clicked.connect(self._choose_guided_colour)
        self.guided_colour_button.setVisible(self.color is not None)
        self._update_guided_colour_button()
        layout.addWidget(self.guided_colour_button)

        self.look_sliders: dict[str, QSlider] = {}
        self.look_spins: dict[str, QDoubleSpinBox] = {}
        grid = QGridLayout()
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(4)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)
        for key, label in (
            ("intensity", "Brightness"),
            ("particle_size", "Particle size"),
            ("spawn_rate", "Spawn rate"),
            ("lifetime", "Lifetime"),
        ):
            self._add_guided_look_row(grid, key, label)

        self.decoder_reason = QLabel("")
        self.decoder_reason.setObjectName("new_item_warning")
        self.decoder_reason.setWordWrap(True)
        self.decoder_reason.setVisible(False)
        layout.addWidget(self.decoder_reason)
        self.guided_restore_button = QPushButton("Restore defaults")
        self.guided_restore_button.clicked.connect(self.restore_defaults)
        layout.addWidget(self.guided_restore_button)

    def _add_guided_look_row(self, grid: QGridLayout, key: str, label: str) -> None:
        row = grid.rowCount()
        grid.addWidget(QLabel(label), row, 0)
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(-1000, 1000)
        slider.setSingleStep(25)
        slider.setPageStep(100)
        slider.setValue(self._factor_to_slider(float(getattr(self, key))))
        spin = QDoubleSpinBox()
        spin.setRange(0.05, 20.0)
        spin.setDecimals(2)
        spin.setSingleStep(0.1)
        spin.setValue(float(getattr(self, key)))
        spin.setMinimumWidth(88)
        spin.setMaximumWidth(100)
        slider.valueChanged.connect(lambda value, name=key: self._guided_look_slider_changed(name, value))
        spin.valueChanged.connect(lambda value, name=key: self._guided_look_spin_changed(name, value))
        grid.addWidget(slider, row, 1)
        grid.addWidget(spin, row, 2)
        self.look_sliders[key] = slider
        self.look_spins[key] = spin

    def _hide_compatibility_controls(self) -> None:
        for widget in (
            *getattr(self, "_compatibility_only_widgets", ()),
            self.invert_orbit_x_checkbox,
            self.invert_orbit_y_checkbox,
            self.size_label,
            self.legend_toggle,
            self.emitters_toggle,
            self.caveat,
            self.trail_button,
            self.effect_name_label,
            self.showing_label,
        ):
            widget.setVisible(False)

    @staticmethod
    def _factor_to_slider(value: float) -> int:
        bounded = max(0.05, min(20.0, float(value)))
        return int(round(math.log(bounded) / math.log(20.0) * 1000.0))

    @staticmethod
    def _slider_to_factor(value: int) -> float:
        return 20.0 ** (float(value) / 1000.0)

    def _guided_look_slider_changed(self, key: str, value: int) -> None:
        spin = self.look_spins[key]
        factor = self._slider_to_factor(value)
        spin.blockSignals(True)
        spin.setValue(factor)
        spin.blockSignals(False)
        setattr(self, key, float(spin.value()))
        self.look_changed.emit()

    def _guided_look_spin_changed(self, key: str, value: float) -> None:
        setattr(self, key, float(value))
        slider = self.look_sliders[key]
        slider.blockSignals(True)
        slider.setValue(self._factor_to_slider(float(value)))
        slider.blockSignals(False)
        self.look_changed.emit()

    def _update_guided_colour_button(self) -> None:
        button = getattr(self, "guided_colour_button", None)
        if button is None:
            return
        if self.color is None:
            button.setStyleSheet("")
            return
        from PySide6.QtGui import QColor

        tint = QColor.fromRgbF(*(max(0.0, min(1.0, float(c))) for c in self.color[:3]))
        button.setStyleSheet(f"border-bottom: 4px solid {tint.name()};")

    def _guided_colour_mode_changed(self, shipped: bool) -> None:
        self.guided_colour_button.setVisible(not shipped)
        if shipped:
            self.color = None
        elif self.color is None:
            self.color = (1.0, 1.0, 1.0)
        self._update_guided_colour_button()
        self.look_changed.emit()

    def _choose_guided_colour(self) -> None:
        from PySide6.QtGui import QColor
        from PySide6.QtWidgets import QColorDialog

        start = QColor.fromRgbF(*(self.color or (1.0, 0.47, 0.12)))
        chosen = QColorDialog.getColor(start, self, "Effect colour")
        if not chosen.isValid():
            return
        self.color = (chosen.redF(), chosen.greenF(), chosen.blueF())
        self.colour_as_shipped.blockSignals(True)
        self.colour_as_shipped.setChecked(False)
        self.colour_as_shipped.blockSignals(False)
        self._update_guided_colour_button()
        self.look_changed.emit()

    def set_look(
        self,
        *,
        color: Optional[Vec3],
        intensity: float,
        particle_size: float,
        spawn_rate: float,
        lifetime: float,
    ) -> None:
        self.color = None if color is None else tuple(float(v) for v in color)
        self.intensity = float(intensity)
        self.particle_size = float(particle_size)
        self.spawn_rate = float(spawn_rate)
        self.lifetime = float(lifetime)
        if not hasattr(self, "look_spins"):
            return
        self.colour_as_shipped.blockSignals(True)
        self.colour_as_shipped.setChecked(self.color is None)
        self.colour_as_shipped.blockSignals(False)
        self.guided_colour_button.setVisible(self.color is not None)
        self._update_guided_colour_button()
        for key in ("intensity", "particle_size", "spawn_rate", "lifetime"):
            value = float(getattr(self, key))
            self.look_spins[key].blockSignals(True)
            self.look_spins[key].setValue(value)
            self.look_spins[key].blockSignals(False)
            self.look_sliders[key].blockSignals(True)
            self.look_sliders[key].setValue(self._factor_to_slider(value))
            self.look_sliders[key].blockSignals(False)

    def set_decoder_reason(self, reason: str = "") -> None:
        message = str(reason or "").strip()
        self.decoder_reason.setText(message)
        self.decoder_reason.setVisible(bool(message))
        enabled = not bool(message)
        self.colour_as_shipped.setEnabled(enabled)
        self.guided_colour_button.setEnabled(enabled)
        for control in (*self.look_sliders.values(), *self.look_spins.values()):
            control.setEnabled(enabled)

    def restore_defaults(self) -> None:
        self._set_numbers((0.0, 0.0, 0.0), 1.0, (0.0, 0.0, 0.0))
        self.set_look(color=None, intensity=1.0, particle_size=1.0, spawn_rate=1.0, lifetime=1.0)
        self.look_changed.emit()
        self._sync_host()

    def _guided_anchor_changed(self, _index: int) -> None:
        self._put_it_at(str(self.anchor_choice.currentData() or "origin"))

    def _frame_subject(self) -> None:
        if not self.show_reach.isChecked():
            self.show_reach.setChecked(True)
        self._point_camera()
