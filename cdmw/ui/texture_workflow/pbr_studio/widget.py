"""PySide6 PBR Studio widget embedded as a mode in Make > Textures."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
import threading
from typing import Optional

from PySide6.QtCore import Qt, QTimer
from shiboken6 import isValid
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSlider,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from cdmw.ui.button_icons import button_icon, icon_button
from cdmw.ui.texture_workflow.pbr_studio.canvas import PbrStudioCanvas
from cdmw.ui.texture_workflow.pbr_studio.export import export_packed_pbr_set, planned_export_files
from cdmw.ui.texture_workflow.pbr_studio.history import clone_document
from cdmw.ui.texture_workflow.pbr_studio.image_files import companion_maps, game_companion_maps, load_image_rgba8
from cdmw.ui.texture_workflow.pbr_studio.state import (
    PBR_STUDIO_CHANNELS,
    PbrStudioState,
    compute_layout_overlap,
    load_mesh_uvs,
    overlap_warning_text,
)
from cdmw.ui.wrapping_layout import WrappingLayout

BLEND_MODE_LABELS = {
    "normal": "Normal",
    "multiply": "Multiply",
    "screen": "Screen",
    "overlay": "Overlay",
    "darken": "Darken",
    "lighten": "Lighten",
    "soft_light": "Soft Light",
    "hard_light": "Hard Light",
    "color_dodge": "Color Dodge",
    "color_burn": "Color Burn",
    "linear_dodge": "Linear Dodge",
    "difference": "Difference",
    "exclusion": "Exclusion",
    "reoriented_normal": "Reoriented Normal",
}

#: How often the widget looks for a finished UV overlap count (ms).
OVERLAP_POLL_MS = 60
MAP_LABELS = {"albedo": "base color", "normal": "normal", "material": "material"}


class PbrStudioWidget(QWidget):
    """Multi-channel PBR Texture-Set editor with layers, blend modes, UV wireframe, and packed export."""

    def __init__(self, *, shell=None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.shell = shell
        self.state = PbrStudioState()
        self._syncing_ui = False
        self._last_uv: Optional[tuple[float, float]] = None
        self._shown_texture: Optional[Path] = None
        # The UV overlap count is pure NumPy and slow on dense meshes: one worker thread
        # computes it, and a timer picks up the result for the layout it was asked for.
        self._overlap_executor: Optional[ThreadPoolExecutor] = None
        self._overlap_future: Optional[Future] = None
        self._overlap_future_key = None
        self._overlap_timer = QTimer(self)
        self._overlap_timer.setInterval(OVERLAP_POLL_MS)
        self._overlap_timer.timeout.connect(self._collect_uv_overlap)
        self._slider_undo_pushed = False
        self._io_executor: Optional[ThreadPoolExecutor] = None
        self._io_future: Optional[Future] = None
        self._io_meta: tuple[object, ...] = ()
        self._io_stop_event = threading.Event()
        self._io_timer = QTimer(self)
        self._io_timer.setInterval(OVERLAP_POLL_MS)
        self._io_timer.timeout.connect(self._collect_io_result)
        # A dragged slider asks for the picture more often than it can be made.
        self._canvas_timer = QTimer(self)
        self._canvas_timer.setSingleShot(True)
        self._canvas_timer.setInterval(0)
        self._canvas_timer.timeout.connect(self._refresh_canvas)
        self.setObjectName("PbrStudioWidget")

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)
        root.addLayout(self._build_toolbar())
        self._main_splitter = self._build_main_splitter()
        root.addWidget(self._main_splitter, stretch=1)

        self.overlap_warning_label = QLabel()
        self.overlap_warning_label.setObjectName("pbr_studio_overlap_warning")
        self.overlap_warning_label.setWordWrap(True)
        self.overlap_warning_label.setVisible(False)
        root.addWidget(self.overlap_warning_label)
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)
        self._sync_all_views()
        self._request_uv_overlap()

    def _build_toolbar(self) -> WrappingLayout:
        bar = WrappingLayout()
        bar.setSpacing(4)
        self.open_albedo_button = QPushButton("Open Base Color...")
        self.open_albedo_button.clicked.connect(lambda: self._open_map_dialog("albedo"))
        self.open_normal_button = QPushButton("Open Normal...")
        self.open_normal_button.setToolTip("The normal map of this texture, usually ending in _n.")
        self.open_normal_button.clicked.connect(lambda: self._open_map_dialog("normal"))
        self.open_material_button = QPushButton("Open Material...")
        self.open_material_button.setToolTip("The material map of this texture (roughness and metalness), usually ending in _sp.")
        self.open_material_button.clicked.connect(lambda: self._open_map_dialog("material"))
        self.open_uv_mesh_button = QPushButton("Load UV Mesh...")
        self.open_uv_mesh_button.setToolTip("Show where a model's faces lie on the texture.")
        self.open_uv_mesh_button.clicked.connect(self._open_uv_mesh_dialog)
        self.undo_button = icon_button("undo", "Undo")
        self.undo_button.clicked.connect(self._handle_undo)
        self.redo_button = icon_button("redo", "Redo")
        self.redo_button.clicked.connect(self._handle_redo)
        self.open_3d_button = QPushButton("Open in Mesh Editor")
        self.open_3d_button.clicked.connect(self._open_in_mesh_editor)
        self.demo_button = QPushButton("Load Demo")
        self.demo_button.clicked.connect(self._handle_load_demo)
        for btn in (
            self.open_albedo_button,
            self.open_normal_button,
            self.open_material_button,
            self.open_uv_mesh_button,
            self.undo_button,
            self.redo_button,
            self.open_3d_button,
            self.demo_button,
        ):
            bar.addWidget(btn)
        return bar

    def _build_main_splitter(self) -> QSplitter:
        self.canvas = PbrStudioCanvas()
        self.canvas.stroke_started.connect(self._on_stroke_started)
        self.canvas.stroke_moved.connect(self._on_stroke_moved)
        self.canvas.stroke_finished.connect(self._on_stroke_finished)

        splitter = QSplitter(Qt.Horizontal)
        splitter.addWidget(self._build_left_controls())
        splitter.addWidget(self.canvas)

        splitter.addWidget(self._build_right_layers_panel())
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setStretchFactor(2, 0)
        splitter.setSizes([266, 700, 290])
        return splitter

    def _build_left_controls(self) -> QWidget:
        panel = QWidget()
        panel.setMinimumWidth(236)
        panel.setMaximumWidth(290)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)

        view_box = QGroupBox("View")
        view_form = QFormLayout(view_box)
        view_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.channel_combo = QComboBox()
        for key, label in PBR_STUDIO_CHANNELS:
            self.channel_combo.addItem(label, key)
        self.channel_combo.currentIndexChanged.connect(self._on_channel_changed)
        view_form.addRow("Channel", self.channel_combo)

        self.uv_wireframe_check = QCheckBox("Show UV Wireframe")
        self.uv_wireframe_check.setChecked(self.state.show_uv_wireframe)
        self.uv_wireframe_check.toggled.connect(self._on_uv_wireframe_toggled)
        view_form.addRow(self.uv_wireframe_check)

        self.uv_overlap_check = QCheckBox("Show UV Overlap")
        self.uv_overlap_check.setObjectName("pbr_studio_uv_overlap_check")
        self.uv_overlap_check.setToolTip(
            "Tint texels that overlapping UVs share: orange where triangles stack, magenta where a mirrored island shares them."
        )
        self.uv_overlap_check.setChecked(self.state.show_uv_overlap)
        self.uv_overlap_check.toggled.connect(self._on_uv_overlap_toggled)
        view_form.addRow(self.uv_overlap_check)

        self.normal_y_invert_check = QCheckBox("Flip Normal Y (DX/GL)")
        self.normal_y_invert_check.setChecked(self.state.normal_y_inverted)
        self.normal_y_invert_check.toggled.connect(self._on_normal_y_inverted_toggled)
        view_form.addRow(self.normal_y_invert_check)

        self.dilation_spin = QSpinBox()
        self.dilation_spin.setRange(0, 64)
        self.dilation_spin.setValue(self.state.seam_dilation_px)
        self.dilation_spin.valueChanged.connect(self._on_dilation_changed)
        view_form.addRow("Seam Dilation (px)", self.dilation_spin)

        reset_view_btn = QPushButton("Reset Zoom / Pan")
        reset_view_btn.clicked.connect(self.canvas.reset_view)
        view_form.addRow(reset_view_btn)
        layout.addWidget(view_box)

        brush_box = QGroupBox("Brush")
        brush_form = QFormLayout(brush_box)
        brush_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.color_button = QPushButton("Pick Albedo Color")
        self.color_button.clicked.connect(self._pick_brush_color)
        brush_form.addRow("Color", self.color_button)

        self.radius_slider = self._make_slider(2, 256, int(self.state.brush.radius_px), self._on_brush_changed)
        brush_form.addRow("Size (px)", self._slider_with_value(self.radius_slider))
        self.hardness_slider = self._make_slider(5, 99, int(self.state.brush.hardness * 100), self._on_brush_changed)
        brush_form.addRow("Hardness", self._slider_with_value(self.hardness_slider))
        self.opacity_slider = self._make_slider(5, 100, int(self.state.brush.opacity * 100), self._on_brush_changed)
        brush_form.addRow("Opacity", self._slider_with_value(self.opacity_slider))
        self.brush_roughness_slider = self._make_slider(0, 100, int(self.state.brush.roughness * 100), self._on_brush_changed)
        brush_form.addRow("Roughness", self._slider_with_value(self.brush_roughness_slider))
        self.brush_metalness_slider = self._make_slider(0, 100, int(self.state.brush.metalness * 100), self._on_brush_changed)
        brush_form.addRow("Metalness", self._slider_with_value(self.brush_metalness_slider))

        self.paint_color_check = QCheckBox("Paint Base Color")
        self.paint_color_check.setChecked(True)
        self.paint_color_check.toggled.connect(self._on_brush_changed)
        brush_form.addRow(self.paint_color_check)
        self.paint_roughness_check = QCheckBox("Paint Roughness")
        self.paint_roughness_check.setChecked(True)
        self.paint_roughness_check.toggled.connect(self._on_brush_changed)
        brush_form.addRow(self.paint_roughness_check)
        self.paint_metalness_check = QCheckBox("Paint Metalness")
        self.paint_metalness_check.setChecked(True)
        self.paint_metalness_check.toggled.connect(self._on_brush_changed)
        brush_form.addRow(self.paint_metalness_check)

        layout.addWidget(brush_box)
        layout.addStretch(1)
        return panel

    def _build_right_layers_panel(self) -> QWidget:
        panel = QWidget()
        panel.setMinimumWidth(240)
        panel.setMaximumWidth(340)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)

        layers_box = QGroupBox("Layers")
        layers_layout = QVBoxLayout(layers_box)
        btn_row = QHBoxLayout()
        btn_row.setSpacing(4)
        self.add_paint_btn = QPushButton("Paint")
        self.add_paint_btn.setIcon(button_icon("plus"))
        self.add_paint_btn.setToolTip("Add a paint layer")
        self.add_paint_btn.clicked.connect(self._add_paint_layer)
        self.add_fill_btn = QPushButton("Fill")
        self.add_fill_btn.setIcon(button_icon("plus"))
        self.add_fill_btn.setToolTip("Add a fill layer")
        self.add_fill_btn.clicked.connect(self._add_fill_layer)
        self.delete_layer_btn = icon_button("trash", "Delete the chosen layer")
        self.delete_layer_btn.clicked.connect(self._delete_layer)
        self.move_up_btn = icon_button("up", "Move the layer up")
        self.move_up_btn.clicked.connect(lambda: self._move_layer(1))
        self.move_down_btn = icon_button("down", "Move the layer down")
        self.move_down_btn.clicked.connect(lambda: self._move_layer(-1))
        for b in (self.add_paint_btn, self.add_fill_btn):
            btn_row.addWidget(b)
        btn_row.addStretch(1)
        for b in (self.move_up_btn, self.move_down_btn, self.delete_layer_btn):
            btn_row.addWidget(b)
        layers_layout.addLayout(btn_row)

        self.layer_list = QListWidget()
        self.layer_list.currentRowChanged.connect(self._on_layer_selected)
        self.layer_list.itemChanged.connect(self._on_layer_ticked)
        layers_layout.addWidget(self.layer_list, stretch=1)
        layout.addWidget(layers_box, stretch=1)

        props_box = QGroupBox("Chosen Layer")
        props_form = QFormLayout(props_box)
        props_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.layer_visible_check = QCheckBox("Visible")
        self.layer_visible_check.toggled.connect(self._on_layer_props_changed)
        props_form.addRow(self.layer_visible_check)

        self.blend_mode_combo = QComboBox()
        for mode, label in BLEND_MODE_LABELS.items():
            self.blend_mode_combo.addItem(label, mode)
        self.blend_mode_combo.currentIndexChanged.connect(self._on_blend_mode_changed)
        props_form.addRow("Blend Mode", self.blend_mode_combo)

        self.layer_opacity_slider = self._make_slider(0, 100, 100, self._on_layer_props_changed)
        self.layer_opacity_slider.sliderPressed.connect(self._on_slider_pressed)
        self.layer_opacity_slider.sliderReleased.connect(self._on_slider_released)
        props_form.addRow("Opacity", self._slider_with_value(self.layer_opacity_slider))

        self.fill_color_button = QPushButton("Pick Fill Color")
        self.fill_color_button.clicked.connect(self._pick_fill_color)
        props_form.addRow("Fill Color", self.fill_color_button)

        self.fill_roughness_slider = self._make_slider(0, 100, 45, self._on_fill_values_changed)
        self.fill_roughness_slider.sliderPressed.connect(self._on_slider_pressed)
        self.fill_roughness_slider.sliderReleased.connect(self._on_slider_released)
        props_form.addRow("Fill Roughness", self._slider_with_value(self.fill_roughness_slider))
        self.fill_metalness_slider = self._make_slider(0, 100, 0, self._on_fill_values_changed)
        self.fill_metalness_slider.sliderPressed.connect(self._on_slider_pressed)
        self.fill_metalness_slider.sliderReleased.connect(self._on_slider_released)
        props_form.addRow("Fill Metalness", self._slider_with_value(self.fill_metalness_slider))
        layout.addWidget(props_box)
        return panel

    @staticmethod
    def _make_slider(minimum: int, maximum: int, value: int, slot) -> QSlider:
        slider = QSlider(Qt.Horizontal)
        slider.setRange(minimum, maximum)
        slider.setValue(value)
        slider.valueChanged.connect(slot)
        return slider

    @staticmethod
    def _slider_with_value(slider: QSlider) -> QWidget:
        """The slider with its number beside it."""
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        number = QLabel(str(slider.value()))
        number.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        number.setMinimumWidth(number.fontMetrics().horizontalAdvance("000") + 2)
        slider.valueChanged.connect(lambda value: number.setText(str(value)))
        layout.addWidget(slider, stretch=1)
        layout.addWidget(number)
        return row

    def _sync_all_views(self) -> None:
        self._refresh_layer_list()
        self._refresh_layer_props()
        self._refresh_canvas()
        self._refresh_brush_button()
        self._refresh_paint_checks()
        self._refresh_status("Ready")

    def _refresh_paint_checks(self) -> None:
        """Opening a map can change what the brush paints on."""
        brush = self.state.brush
        for box, value in (
            (self.paint_color_check, brush.paint_base_color),
            (self.paint_roughness_check, brush.paint_roughness),
            (self.paint_metalness_check, brush.paint_metalness),
        ):
            box.blockSignals(True)
            box.setChecked(value)
            box.blockSignals(False)

    def _refresh_brush_button(self) -> None:
        r, g, b = self.state.brush.color_rgb
        ink = "black" if 0.299 * r + 0.587 * g + 0.114 * b > 140 else "white"
        self.color_button.setStyleSheet(f"background-color: rgb({r}, {g}, {b}); color: {ink};")
        self.canvas.set_brush_radius(self.state.brush.radius_px)

    def _refresh_canvas(self) -> None:
        self._canvas_timer.stop()
        self.state.take_painted_region()
        self.canvas.set_image_rgba8(self.state.render_channel_rgba8())

    def _refresh_painted_region(self) -> None:
        region = self.state.take_painted_region()
        if region is not None:
            self.canvas.set_image_region(region[0], region[1], self.state.render_channel_rgba8(region=region))

    def _refresh_layer_list(self) -> None:
        self._syncing_ui = True
        try:
            self.layer_list.clear()
            selected_row = -1
            # Display top layer first (reverse order of compositing list)
            for row, layer in enumerate(reversed(self.state.document.layers)):
                item = QListWidgetItem(layer.name)
                item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                item.setCheckState(Qt.Checked if layer.visible else Qt.Unchecked)
                item.setData(Qt.UserRole, layer.layer_id)
                self.layer_list.addItem(item)
                if layer.layer_id == self.state.active_layer_id:
                    selected_row = row
            if selected_row >= 0:
                self.layer_list.setCurrentRow(selected_row)
        finally:
            self._syncing_ui = False

    def _refresh_layer_props(self) -> None:
        self._syncing_ui = True
        try:
            layer = self.state.active_layer()
            has_layer = layer is not None
            self.layer_visible_check.setEnabled(has_layer)
            self.blend_mode_combo.setEnabled(has_layer)
            self.layer_opacity_slider.setEnabled(has_layer)
            is_fill = has_layer and layer.kind == "fill"
            self.fill_color_button.setEnabled(is_fill)
            self.fill_roughness_slider.setEnabled(is_fill and "roughness" in layer.enabled_channels)
            self.fill_metalness_slider.setEnabled(is_fill and "metalness" in layer.enabled_channels)
            if layer is None:
                return
            self.layer_visible_check.setChecked(layer.visible)
            active_ch = "normal" if self.state.view_channel == "normal" else "base_color"
            fallback_mode = "reoriented_normal" if active_ch == "normal" else "normal"
            mode = layer.channel_blend_modes.get(active_ch, fallback_mode)
            idx = self.blend_mode_combo.findData(mode)
            if idx >= 0:
                self.blend_mode_combo.setCurrentIndex(idx)
            self.layer_opacity_slider.setValue(int(round(layer.opacity * 100.0)))
            if is_fill:
                fr = layer.fill_values.get("roughness", (0.45,))[0]
                fm = layer.fill_values.get("metalness", (0.0,))[0]
                self.fill_roughness_slider.setValue(int(round(fr * 100.0)))
                self.fill_metalness_slider.setValue(int(round(fm * 100.0)))
        finally:
            self._syncing_ui = False

    def _refresh_status(self, message: str) -> None:
        doc = self.state.document
        ra_note = "material R/A preserved" if "material" in doc.source_maps else "no material map"
        if self.state.faces:
            mesh_name = self.state.mesh_path.name if self.state.mesh_path is not None else "Demo UV grid"
            mesh_note = f"{mesh_name} ({len(self.state.faces)} tris)"
        else:
            mesh_note = "no UV mesh"
        self.status_label.setText(
            f"{message} · {doc.width}x{doc.height} · {len(doc.layers)} layer(s) · {mesh_note} · {ra_note}"
        )

    def _on_stroke_started(self, u: float, v: float) -> None:
        layer = self.state.active_layer()
        if layer is not None and layer.kind == "paint" and not layer.visible:
            self._refresh_status(f"{layer.name} is hidden. Tick Visible to paint on it")
            return
        brush = self.state.brush
        if not (brush.paint_base_color or brush.paint_roughness or brush.paint_metalness):
            self._refresh_status("Tick what the brush paints: base color, roughness or metalness")
            return
        self.state.begin_stroke()
        self._last_uv = (u, v)
        self.state.paint_dab_uv(u, v)
        if self.state.active_layer() is not layer:
            self._refresh_layer_list()
            self._refresh_layer_props()
        self._refresh_painted_region()

    def _on_stroke_moved(self, u: float, v: float) -> None:
        if self._last_uv is None:
            return
        points = [self._last_uv, (u, v)]
        self._last_uv = (u, v)
        if self.state.paint_stroke_uv(points, skip_first=True):
            self._refresh_painted_region()

    def _on_stroke_finished(self) -> None:
        if self._last_uv is None:
            return
        self._last_uv = None
        self.state.end_stroke()
        self._refresh_status("Stroke committed")

    def _on_channel_changed(self) -> None:
        data = self.channel_combo.currentData()
        if data:
            self.state.view_channel = str(data)
            self._refresh_layer_props()
            self._refresh_canvas()

    def _on_normal_y_inverted_toggled(self, checked: bool) -> None:
        self.state.normal_y_inverted = bool(checked)
        self._refresh_canvas()

    def _on_uv_wireframe_toggled(self, checked: bool) -> None:
        self.state.show_uv_wireframe = bool(checked)
        self._refresh_canvas()

    def _on_uv_overlap_toggled(self, checked: bool) -> None:
        self.state.show_uv_overlap = bool(checked)
        self._refresh_canvas()

    def _request_uv_overlap(self) -> None:
        """Count the current layout's UV overlap on the worker thread."""
        key, width, height, uvs, faces = self.state.uv_overlap_inputs()
        if self.state.current_uv_overlap() is not None or self._overlap_future_key == key:
            return
        if self._overlap_future is not None:
            self._overlap_future.cancel()
        self._refresh_overlap_warning()
        if not uvs or not faces:
            self._overlap_future = None
            self._overlap_future_key = None
            self.state.set_uv_overlap(key, None)
            return
        if self._overlap_executor is None:
            self._overlap_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pbr-uv-overlap")
        self._overlap_future = self._overlap_executor.submit(compute_layout_overlap, width, height, uvs, faces)
        self._overlap_future_key = key
        self._overlap_timer.start()

    def _collect_uv_overlap(self) -> None:
        future = self._overlap_future
        if future is None:
            self._overlap_timer.stop()
            return
        if not future.done():
            return
        self._overlap_timer.stop()
        key = self._overlap_future_key
        self._overlap_future = None
        self._overlap_future_key = None
        if future.cancelled():
            return
        try:
            result = future.result()
        except Exception as exc:  # A bad layout must not take PBR Studio down.
            self._refresh_status(f"Could not count UV overlap: {exc}")
            return
        if self.state.set_uv_overlap(key, result):
            self._refresh_overlap_warning()
            if self.state.show_uv_overlap:
                self._refresh_canvas()
        else:
            # The layout changed while the worker ran: count the new one.
            self._request_uv_overlap()

    def _refresh_overlap_warning(self) -> None:
        text = overlap_warning_text(self.state.current_uv_overlap())
        self.overlap_warning_label.setText(text)
        self.overlap_warning_label.setVisible(bool(text))

    def shutdown_uv_overlap(self) -> None:
        """Stop the overlap and file-I/O workers."""
        self._overlap_timer.stop()
        if self._overlap_future is not None:
            self._overlap_future.cancel()
        self._overlap_future = None
        self._overlap_future_key = None
        if self._overlap_executor is not None:
            self._overlap_executor.shutdown(wait=False, cancel_futures=True)
            self._overlap_executor = None
        self._io_timer.stop()
        if self._io_future is not None:
            self._io_future.cancel()
        self._io_future = None
        self._io_meta = ()
        if self._io_executor is not None:
            self._io_executor.shutdown(wait=False, cancel_futures=True)
            self._io_executor = None

    def _on_dilation_changed(self, value: int) -> None:
        self.state.seam_dilation_px = int(value)

    def _on_brush_changed(self) -> None:
        self.state.brush.radius_px = float(self.radius_slider.value())
        self.state.brush.hardness = float(self.hardness_slider.value()) / 100.0
        self.state.brush.opacity = float(self.opacity_slider.value()) / 100.0
        self.state.brush.roughness = float(self.brush_roughness_slider.value()) / 100.0
        self.state.brush.metalness = float(self.brush_metalness_slider.value()) / 100.0
        self.state.brush.paint_base_color = self.paint_color_check.isChecked()
        self.state.brush.paint_roughness = self.paint_roughness_check.isChecked()
        self.state.brush.paint_metalness = self.paint_metalness_check.isChecked()
        self.canvas.set_brush_radius(self.state.brush.radius_px)

    def _pick_brush_color(self) -> None:
        r, g, b = self.state.brush.color_rgb
        chosen = QColorDialog.getColor(QColor(r, g, b), self, "Brush Base Color")
        if chosen.isValid():
            self.state.brush.color_rgb = (chosen.red(), chosen.green(), chosen.blue())
            self._refresh_brush_button()

    def _pick_fill_color(self) -> None:
        layer = self.state.active_layer()
        if layer is None or layer.kind != "fill":
            return
        cur = layer.fill_values.get("base_color", (0.8, 0.5, 0.25, 1.0))
        chosen = QColorDialog.getColor(
            QColor(int(cur[0] * 255), int(cur[1] * 255), int(cur[2] * 255)),
            self,
            "Fill Layer Color",
        )
        if chosen.isValid():
            self.state.push_undo()
            layer.fill_values["base_color"] = (
                chosen.red() / 255.0,
                chosen.green() / 255.0,
                chosen.blue() / 255.0,
                1.0,
            )
            self._refresh_canvas()

    def _on_layer_selected(self, row: int) -> None:
        if self._syncing_ui or row < 0:
            return
        item = self.layer_list.item(row)
        if item is not None:
            self.state.active_layer_id = str(item.data(Qt.UserRole) or "")
            self._refresh_layer_props()

    def _on_slider_pressed(self) -> None:
        if not self._syncing_ui and self.state.active_layer() is not None:
            self.state.push_undo()
            self._slider_undo_pushed = True

    def _on_slider_released(self) -> None:
        self._slider_undo_pushed = False

    def _on_layer_ticked(self, item: QListWidgetItem) -> None:
        """The tick in front of a layer shows or hides it, like Visible below the list."""

        if self._syncing_ui:
            return
        visible = item.checkState() == Qt.Checked
        wanted = str(item.data(Qt.UserRole))
        layer = next((layer for layer in self.state.document.layers if layer.layer_id == wanted), None)
        if layer is None or layer.visible == visible:
            return
        self.state.push_undo()
        layer.visible = visible
        self._refresh_layer_props()
        self._refresh_canvas()

    def _on_layer_props_changed(self) -> None:
        if self._syncing_ui:
            return
        layer = self.state.active_layer()
        if layer is None:
            return
        if not self._slider_undo_pushed:
            self.state.push_undo()
        layer.visible = self.layer_visible_check.isChecked()
        layer.opacity = float(self.layer_opacity_slider.value()) / 100.0
        self._refresh_layer_list()
        self._canvas_timer.start()

    def _on_blend_mode_changed(self) -> None:
        if self._syncing_ui:
            return
        layer = self.state.active_layer()
        if layer is None:
            return
        if not self._slider_undo_pushed:
            self.state.push_undo()
        mode = str(self.blend_mode_combo.currentData() or "normal")
        if self.state.view_channel == "normal":
            layer.channel_blend_modes["normal"] = mode
        else:
            safe_mode = "normal" if mode == "reoriented_normal" else mode
            for ch in ("base_color", "roughness", "metalness", "ao", "height"):
                layer.channel_blend_modes[ch] = safe_mode
        self._refresh_layer_list()
        self._refresh_canvas()

    def _on_fill_values_changed(self) -> None:
        if self._syncing_ui:
            return
        layer = self.state.active_layer()
        if layer is None or layer.kind != "fill":
            return
        if not self._slider_undo_pushed:
            self.state.push_undo()
        layer.fill_values["roughness"] = (float(self.fill_roughness_slider.value()) / 100.0,)
        layer.fill_values["metalness"] = (float(self.fill_metalness_slider.value()) / 100.0,)
        self._canvas_timer.start()

    def _add_paint_layer(self) -> None:
        self.state.add_paint_layer()
        self._sync_all_views()

    def _add_fill_layer(self) -> None:
        self.state.add_fill_layer()
        self._sync_all_views()

    def _delete_layer(self) -> None:
        if self.state.active_layer_id and self.state.remove_layer(self.state.active_layer_id):
            self._sync_all_views()

    def _move_layer(self, delta: int) -> None:
        if self.state.active_layer_id and self.state.move_layer(self.state.active_layer_id, delta):
            self._sync_all_views()

    def _handle_undo(self) -> None:
        if self.state.undo():
            self._sync_all_views()
            self._refresh_status("Undid change")

    def _handle_redo(self) -> None:
        if self.state.redo():
            self._sync_all_views()
            self._refresh_status("Redid change")

    def _handle_load_demo(self) -> None:
        if not self.state.is_demo and self.state.undo_stack and QMessageBox.question(
            self,
            "PBR Studio",
            "Load the demo? Your layers on the current textures are lost.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        self._shown_texture = None
        self.state.load_demo()
        self._sync_all_views()
        self._request_uv_overlap()
        self._refresh_status("Loaded demo PBR texture set")

    def _set_io_busy(self, busy: bool) -> None:
        enabled = not busy
        for btn in (
            self.demo_button,
            self.open_albedo_button,
            self.open_material_button,
            self.open_normal_button,
            self.open_uv_mesh_button,
            self.open_3d_button,
            self.undo_button,
            self.redo_button,
        ):
            btn.setEnabled(enabled)
        splitter = getattr(self, "_main_splitter", None)
        if splitter is not None and isValid(splitter):
            splitter.setEnabled(enabled)

    def _submit_io(self, fn, meta: tuple[object, ...], busy_status: str) -> None:
        if self._io_future is not None and not self._io_future.done():
            self._refresh_status("Another PBR Studio file operation is still running.")
            return
        if self._io_executor is None:
            self._io_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pbr-studio-io")
        self._io_stop_event.clear()
        self._io_meta = meta
        self._set_io_busy(True)
        self._refresh_status(busy_status)
        self._io_future = self._io_executor.submit(fn)
        self._io_timer.start()

    def _collect_io_result(self) -> None:
        future = self._io_future
        if future is None:
            self._io_timer.stop()
            return
        if not future.done():
            return
        self._io_timer.stop()
        self._io_future = None
        meta = self._io_meta
        self._io_meta = ()
        if not isValid(self) or self._io_stop_event.is_set():
            return
        self._set_io_busy(False)
        kind = meta[0] if meta else ""
        try:
            result = future.result()
        except Exception as exc:
            if kind == "map":
                QMessageBox.warning(self, "PBR Studio", f"Could not load the {meta[1]} texture: {exc}")
            elif kind == "mesh":
                QMessageBox.warning(self, "PBR Studio", f"Could not load UV mesh: {exc}")
            elif kind == "export":
                QMessageBox.warning(self, "PBR Studio", f"Export failed: {exc}")
            self._refresh_status(f"Failed: {exc}")
            if kind == "texture":
                self._shown_texture = None
            return
        if kind == "texture":
            self.state.open_texture_set(result)
            self._sync_all_views()
            self._request_uv_overlap()
            self._refresh_status(f"Opened {meta[1]} ({', '.join(MAP_LABELS[role] for role in result)})")
        elif kind == "map":
            self.state.apply_loaded_maps(result)
            self._sync_all_views()
            self._request_uv_overlap()
            self._refresh_status(f"Loaded {', '.join(path.name for path, _rgba in result.values())}")
        elif kind == "mesh":
            mesh_path, uvs, faces = result
            tri_count = self.state.apply_loaded_mesh_uvs(mesh_path, uvs, faces)
            self._refresh_canvas()
            self._request_uv_overlap()
            self._refresh_status(f"Loaded UV layout ({tri_count} tris)")
        elif kind == "export":
            self.state.mark_saved()
            status = f"Exported {len(result)} file(s) to {meta[1]}"
            if any(path.suffix.lower() == ".dds" for path in self.state.source_paths.values()):
                status += ". Maps opened from a game texture keep its name and format; add them in Replace to build a mod"
            self._refresh_status(status)

    def show_texture(self, path: Path | str, *, chosen: bool = False, game_path: str = "", archives=None) -> None:
        """Open one texture with its normal and material maps, from beside it or from the game.

        A set with edits stays when the page only opens; picking another texture asks first.
        """
        path = Path(path)
        if self._shown_texture == path or (self._io_future is not None and not self._io_future.done()):
            return
        if self.state.undo_stack:
            if not chosen:
                return
            if (self.state.is_demo or self.state.has_unsaved_edits()) and QMessageBox.question(
                self, "PBR Studio", f"Open {path.name}? The edits on the current texture set are discarded.",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            ) != QMessageBox.Yes:
                return
        self._shown_texture = path
        stop = self._io_stop_event

        def load():
            maps = {"albedo": path, **companion_maps(path)}
            maps.update(game_companion_maps(archives, game_path, maps, stop_event=stop))
            return {role: (map_path, load_image_rgba8(map_path)) for role, map_path in maps.items()}

        self._submit_io(
            load,
            ("texture", path.name),
            f"Loading {path.name}...",
        )

    def _open_map_dialog(self, role: str) -> None:
        # The role names the map in the document and is never shown: the user sees its label.
        label = "Base Color" if role == "albedo" else "Material" if role == "material" else "Normal"
        title = ("Open Base Color Texture" if role == "albedo"
                 else "Open Material Texture" if role == "material" else "Open Normal Texture")
        selected, _ = QFileDialog.getOpenFileName(
            self,
            title,
            "",
            "Textures (*.dds *.png *.tga *.bmp *.jpg);;All files (*.*)",
        )
        if not selected:
            return
        path = Path(selected)
        paths = {role: path}
        if role == "albedo":
            opened = () if self.state.is_demo else self.state.document.source_maps
            paths.update((other, file) for other, file in companion_maps(path).items() if other not in opened)
        self._submit_io(
            lambda: {name: (file, load_image_rgba8(file)) for name, file in paths.items()},
            ("map", label, path.name),
            f"Loading {label}: {path.name}...",
        )

    def _open_uv_mesh_dialog(self) -> None:
        selected, _ = QFileDialog.getOpenFileName(
            self,
            "Load UV Mesh",
            "",
            "Meshes (*.pac *.pam *.pamlod *.obj);;All files (*.*)",
        )
        if not selected:
            return
        path = Path(selected)
        self._submit_io(
            lambda: (path, *load_mesh_uvs(path)),
            ("mesh", path.name),
            f"Loading UV mesh: {path.name}...",
        )

    def _export_dialog(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Export Packed PBR Set Folder")
        if not folder:
            return
        out_path = Path(folder)
        self.state.end_stroke()
        existing = [path for path in planned_export_files(self.state.document, out_path, "pbr_studio_export") if path.exists()]
        if existing and QMessageBox.question(
            self,
            "PBR Studio",
            f"{len(existing)} of these files already exist in this folder and are replaced, "
            f"for example {existing[0].name}. Go on?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        doc_snapshot = clone_document(self.state.document)
        uvs_snapshot = tuple(self.state.uvs)
        faces_snapshot = tuple(self.state.faces)
        dilation_px = int(self.state.seam_dilation_px)
        self._submit_io(
            lambda: export_packed_pbr_set(
                doc_snapshot,
                out_path,
                "pbr_studio_export",
                uvs=uvs_snapshot,
                faces=faces_snapshot,
                dilation_px=dilation_px,
            ),
            ("export", folder),
            f"Exporting packed PBR set to {out_path.name}...",
        )

    def _open_in_mesh_editor(self) -> None:
        if self.shell is None or not hasattr(self.shell, "_activate_tool_key"):
            self._refresh_status("Mesh Editor shell bridge unavailable")
            return
        self.shell._activate_tool_key("mesh_editor")
        tab = getattr(self.shell, "mesh_editor_tab", None)
        if tab is None or self.state.mesh_path is None:
            self._refresh_status("Switched to 3D Mesh Editor (open a PAC/OBJ mesh and expand '3D PBR Paint')")
            return
        widget = tab.ensure_widget() if hasattr(tab, "ensure_widget") else None
        if widget is not None and hasattr(widget, "open_mesh_file_session_async"):
            widget.open_mesh_file_session_async(self.state.mesh_path)
            self._refresh_status(f"Opened {self.state.mesh_path.name} in 3D Mesh Editor")

    def shutdown(self) -> None:
        self._io_stop_event.set()
        self.shutdown_uv_overlap()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        self.shutdown()
        super().closeEvent(event)
