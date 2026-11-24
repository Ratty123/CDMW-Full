"""HUD Canvas page: an approximate QPainter layout of the HUD components on four screen shapes.

The canvas draws the Quick-Tweak targets where `cdmw.domain.ui_hud.layout_engine`
places them for the chosen viewport (16:9, 16:10, 21:9, 32:9) and safe-zone frame,
with the recipe's edits applied, so a change made anywhere shows here. Click a
component to select it; drag it to move it; drag a corner handle to scale it. A drag
is previewed live and committed once, on release, as the same Quick-Tweak state the
sliders write (one Undo step). Sprites and the label font load lazily on the studio's
worker the first time the page is shown; until then, and for components without a
sprite, plain boxes are drawn. An optional screenshot backdrop is drawn behind.

The page is badged "Approximate Layout Preview": it models only the targets' own CSS
rules and proves nothing about how the game draws its HUD.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QImage, QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from cdmw.domain.ui_hud.layout_engine import (
    FRAMES,
    VIEWPORTS,
    HudLayout,
    hud_boxes,
    moved_state,
    scaled_state,
    viewport_by_id,
)
from cdmw.domain.ui_hud.quick_tweaks import (
    SAFE_ZONE_FILE,
    TWEAK_TARGETS,
    TweakState,
    managed_keys,
    target_by_id,
    tweak_edits,
)

BADGE = "Approximate Layout Preview"
HANDLE = 8.0
COMBINED = "combined"


def _fit(image: QImage, rect: QRectF) -> QRectF:
    """`rect`'s largest centred sub-rectangle with the image's aspect ratio (sprites are not stretched)."""

    if image.width() <= 0 or image.height() <= 0 or rect.width() <= 0 or rect.height() <= 0:
        return rect
    scale = min(rect.width() / image.width(), rect.height() / image.height())
    width, height = image.width() * scale, image.height() * scale
    return QRectF(rect.center().x() - width / 2.0, rect.center().y() - height / 2.0, width, height)


class HudCanvasView(QWidget):
    """The drawing surface. Works in logical HUD px; maps them to widget pixels to fit."""

    selected = Signal(str)
    move_committed = Signal(str, float, float)
    scale_committed = Signal(str, float)

    def __init__(self, page: "HudCanvasPage") -> None:
        super().__init__()
        self.setObjectName("uiHudCanvasView")
        self.page = page
        self.layout_data: Optional[HudLayout] = None
        self.selected_id = ""
        self.images: dict[str, QImage] = {}
        self.backdrop: Optional[QImage] = None
        self.font_family = ""
        self._drag: Optional[dict] = None
        self.setMouseTracking(True)
        self.setMinimumSize(480, 270)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    # --- mapping ------------------------------------------------------------------------

    def _mapping(self) -> tuple[float, float, float]:
        if self.layout_data is None:
            return 1.0, 0.0, 0.0
        screen = self.layout_data.frame.screen
        margin = 12.0
        scale = max(1e-6, min((self.width() - 2 * margin) / screen.w, (self.height() - 2 * margin) / screen.h))
        ox = (self.width() - screen.w * scale) / 2.0
        oy = (self.height() - screen.h * scale) / 2.0
        return scale, ox, oy

    def to_widget(self, rect) -> QRectF:
        scale, ox, oy = self._mapping()
        return QRectF(ox + rect.x * scale, oy + rect.y * scale, rect.w * scale, rect.h * scale)

    def to_logical(self, point: QPointF) -> tuple[float, float]:
        scale, ox, oy = self._mapping()
        return (point.x() - ox) / scale, (point.y() - oy) / scale

    def _preview_rect(self, box):
        rect = box.rect
        drag = self._drag
        if drag and drag["id"] == box.id:
            if drag["mode"] == "move":
                return rect.moved(drag["dx"], drag["dy"])
            factor = drag["factor"]
            ox = rect.x + rect.w * box.origin[0]
            oy = rect.y + rect.h * box.origin[1]
            from cdmw.domain.ui_hud.layout_engine import Rect

            return Rect(ox - (ox - rect.x) * factor, oy - (oy - rect.y) * factor, rect.w * factor, rect.h * factor)
        return rect

    def _handles(self, rect: QRectF) -> list[QRectF]:
        half = HANDLE / 2.0
        return [QRectF(point.x() - half, point.y() - half, HANDLE, HANDLE)
                for point in (rect.topLeft(), rect.topRight(), rect.bottomLeft(), rect.bottomRight())]

    # --- painting -----------------------------------------------------------------------

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt name
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(24, 26, 30))
        data = self.layout_data
        if data is None:
            painter.setPen(QColor(200, 200, 200))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Waiting for the game's UI files...")
            painter.end()
            return
        screen = self.to_widget(data.frame.screen)
        if self.backdrop is not None and not self.backdrop.isNull():
            painter.drawImage(screen, self.backdrop)
        else:
            painter.fillRect(screen, QColor(46, 52, 60))
        painter.setPen(QPen(QColor(120, 120, 120), 1))
        painter.drawRect(screen)
        frame = self.to_widget(data.frame.rect)
        if data.frame.rect != data.frame.screen:
            painter.setPen(QPen(QColor(90, 170, 255), 1, Qt.PenStyle.DashLine))
            painter.drawRect(frame)
            painter.drawText(frame.adjusted(4, 2, -4, -2), Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight,
                             f"safe zone {data.frame.rect.w:.0f} x {data.frame.rect.h:.0f}")
        font = QFont(self.font_family) if self.font_family else QFont()
        font.setPointSizeF(max(7.0, min(11.0, screen.height() / 60.0)))
        painter.setFont(font)
        for box in data.boxes:
            rect = self.to_widget(self._preview_rect(box))
            chosen = box.id == self.selected_id
            painter.setOpacity(box.opacity if box.visible else 0.35)
            image = self.images.get(box.id)
            painter.fillRect(rect, QColor(80, 140, 200, 70 if box.visible else 25))
            if image is not None and box.visible:
                painter.drawImage(_fit(image, rect), image)
            painter.setOpacity(1.0)
            pen = QPen(QColor(255, 200, 60) if chosen else QColor(200, 220, 240), 2 if chosen else 1)
            if not box.visible:
                pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawRect(rect)
            label = box.label + ("" if box.visible else " (hidden)")
            painter.drawText(rect.adjusted(3, 2, -3, -2), Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft
                             | Qt.TextFlag.TextWordWrap, label)
            if chosen:
                painter.setBrush(QColor(255, 200, 60))
                for handle in self._handles(rect):
                    painter.drawRect(handle)
                painter.setBrush(Qt.BrushStyle.NoBrush)
        badge = f"{BADGE}: {data.frame.viewport.label}"
        metrics = painter.fontMetrics()
        width, height = metrics.horizontalAdvance(badge) + 12, metrics.height() + 6
        backing = QRectF(screen.right() - width - 6, screen.bottom() - height - 6, width, height)
        painter.fillRect(backing, QColor(20, 20, 20, 200))
        painter.setPen(QColor(255, 230, 150))
        painter.drawText(backing, Qt.AlignmentFlag.AlignCenter, badge)
        painter.end()

    # --- mouse --------------------------------------------------------------------------

    def _box_at(self, point: QPointF):
        if self.layout_data is None:
            return None
        x, y = self.to_logical(point)
        return self.layout_data.hit(x, y)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt name
        if event.button() != Qt.MouseButton.LeftButton or self.layout_data is None:
            return
        point = event.position()
        current = self.layout_data.box(self.selected_id) if self.selected_id else None
        if current is not None:
            rect = self.to_widget(current.rect)
            for handle in self._handles(rect):
                if handle.adjusted(-3, -3, 3, 3).contains(point):
                    center = rect.center()
                    start = max(1.0, (point - center).manhattanLength())
                    self._drag = {"id": current.id, "mode": "scale", "start": start, "center": center, "factor": 1.0}
                    return
        box = self._box_at(point)
        self.selected_id = box.id if box is not None else ""
        self.selected.emit(self.selected_id)
        if box is not None:
            x, y = self.to_logical(point)
            self._drag = {"id": box.id, "mode": "move", "x": x, "y": y, "dx": 0.0, "dy": 0.0}
        self.update()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt name
        drag = self._drag
        if drag is None:
            return
        if drag["mode"] == "move":
            x, y = self.to_logical(event.position())
            drag["dx"], drag["dy"] = x - drag["x"], y - drag["y"]
        else:
            distance = max(1.0, (event.position() - drag["center"]).manhattanLength())
            drag["factor"] = max(0.1, min(4.0, distance / drag["start"]))
        self.update()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt name
        drag, self._drag = self._drag, None
        if drag is None or event.button() != Qt.MouseButton.LeftButton:
            return
        if drag["mode"] == "move" and (abs(drag["dx"]) >= 1 or abs(drag["dy"]) >= 1):
            self.move_committed.emit(drag["id"], drag["dx"], drag["dy"])
        elif drag["mode"] == "scale" and abs(drag["factor"] - 1.0) > 0.01:
            self.scale_committed.emit(drag["id"], drag["factor"])
        self.update()


class HudCanvasPage(QWidget):
    def __init__(self, studio) -> None:
        super().__init__()
        self.setObjectName("uiHudCanvasPage")
        self.studio = studio
        self._assets_requested = False
        self.sprite_names: dict[str, str] = {}
        outer = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.badge = QLabel(BADGE)
        self.badge.setObjectName("uiHudCanvasBadge")
        self.badge.setToolTip("Drawn from the components' own CSS rules on a 1920 x 1080 reference. It does not show "
                              "how the game renders its HUD.")
        self.badge.setStyleSheet("QLabel { border: 1px solid #c9a227; border-radius: 4px; padding: 1px 6px; }")
        bar.addWidget(self.badge)
        self.viewport = QComboBox()
        self.viewport.setObjectName("uiHudCanvasViewport")
        for viewport in VIEWPORTS:
            self.viewport.addItem(viewport.label, viewport.id)
        self.frame = QComboBox()
        self.frame.setObjectName("uiHudCanvasFrame")
        for frame_id, label, _selector in FRAMES:
            self.frame.addItem(f"Frame: {label}", frame_id)
        self.frame.setCurrentIndex(1)
        self.mode = QComboBox()
        self.mode.setObjectName("uiHudCanvasMode")
        self.mode.addItem("Combined gameplay HUD", COMBINED)
        for target in TWEAK_TARGETS:
            self.mode.addItem(f"Single view: {target.label}", target.id)
        for combo in (self.viewport, self.frame, self.mode):
            combo.currentIndexChanged.connect(self.refresh)
            bar.addWidget(combo)
        bar.addStretch(1)
        self.backdrop_button = QPushButton("Screenshot backdrop...")
        self.backdrop_button.setObjectName("uiHudCanvasBackdrop")
        self.backdrop_button.clicked.connect(self.choose_backdrop)
        self.clear_backdrop_button = QPushButton("Clear backdrop")
        self.clear_backdrop_button.setObjectName("uiHudCanvasClearBackdrop")
        self.clear_backdrop_button.clicked.connect(self.clear_backdrop)
        self.reset_button = QPushButton("Reset selected")
        self.reset_button.setObjectName("uiHudCanvasReset")
        self.reset_button.clicked.connect(self.reset_selected)
        for button in (self.backdrop_button, self.clear_backdrop_button, self.reset_button):
            bar.addWidget(button)
        outer.addLayout(bar)
        self.view = HudCanvasView(self)
        self.view.selected.connect(self._selected)
        self.view.move_committed.connect(self.commit_move)
        self.view.scale_committed.connect(self.commit_scale)
        outer.addWidget(self.view, 1)
        self.info = QLabel("Click a component to select it, drag it to move it, drag a corner to scale it.")
        self.info.setObjectName("uiHudCanvasInfo")
        self.info.setWordWrap(True)
        outer.addWidget(self.info)
        studio.recipe_changed.connect(self.refresh)

    # --- studio hooks -------------------------------------------------------------------

    def on_index_ready(self) -> None:
        self.refresh()
        if self.isVisible():
            self.request_assets()

    def on_recipe_replaced(self) -> None:
        self.refresh()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt name
        super().showEvent(event)
        self.request_assets()

    # --- layout -------------------------------------------------------------------------

    def targets(self):
        mode = str(self.mode.currentData() or COMBINED)
        if mode == COMBINED:
            return list(TWEAK_TARGETS)
        target = target_by_id(mode)
        return [target] if target is not None else []

    def _properties(self, file: str, path: tuple):
        document = self.studio.document(file)
        if document is None:
            return None
        block = document.find(path)
        return block.properties() if block is not None else None

    def refresh(self, *_args) -> None:
        if self.studio.index is None:
            return
        viewport = viewport_by_id(str(self.viewport.currentData() or "16:9"))
        layout = hud_boxes(viewport, self.targets(), self._properties, self.studio.recipe.css,
                           frame_id=str(self.frame.currentData() or "max-size"), safe_zone_file=SAFE_ZONE_FILE,
                           sprites=self.sprite_names)
        self.view.layout_data = layout
        if self.view.selected_id and layout.box(self.view.selected_id) is None:
            self.view.selected_id = ""
        self._describe()
        self.view.update()

    def _selected(self, target_id: str) -> None:
        self._describe()

    def _describe(self) -> None:
        layout = self.view.layout_data
        box = layout.box(self.view.selected_id) if layout and self.view.selected_id else None
        if box is None:
            missing = ", ".join(layout.missing) if layout and layout.missing else ""
            self.info.setText("Click a component to select it, drag it to move it, drag a corner to scale it."
                              + (f" Not in the game files: {missing}." if missing else ""))
            return
        rect = box.rect
        state = self._state(box.id)
        text = (f"{box.label}: {rect.w:.0f} x {rect.h:.0f} at ({rect.x:.0f}, {rect.y:.0f}) logical px; "
                f"moved {state.dx:+d}, {state.dy:+d}; scale {state.scale:.2f}.")
        if box.sprite:
            text += f" Sprite: {box.sprite}."
        if box.notes:
            text += " Approximate: " + "; ".join(box.notes) + "."
        self.info.setText(text)

    # --- edits --------------------------------------------------------------------------

    def _state(self, target_id: str) -> TweakState:
        return TweakState.from_data(self.studio.recipe.tweaks.get(target_id, {}))

    def _write(self, target_id: str, state: TweakState) -> bool:
        target = target_by_id(target_id)
        if target is None or self.studio.index is None:
            return False
        document = self.studio.document(target.file)
        if document is None:
            self.info.setText(f"{target.file} is not in the game files.")
            return False
        self.studio.replace_css(managed_keys(target), tweak_edits(target, state, document), tweak_key=target.id,
                                tweak_data=None if state.is_default else state.to_data())
        return True

    def commit_move(self, target_id: str, dx: float, dy: float) -> bool:
        return self._write(target_id, moved_state(self._state(target_id), dx, dy))

    def commit_scale(self, target_id: str, factor: float) -> bool:
        return self._write(target_id, scaled_state(self._state(target_id), factor))

    def reset_selected(self) -> None:
        if self.view.selected_id:
            self._write(self.view.selected_id, TweakState())

    # --- backdrop and assets ------------------------------------------------------------

    def choose_backdrop(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(self, "Screenshot backdrop", "",
                                                    "Images (*.png *.jpg *.jpeg *.bmp)")
        if path:
            self.set_backdrop(Path(path))

    def set_backdrop(self, path: Path) -> bool:
        image = QImage(str(path))
        if image.isNull():
            self.info.setText(f"{Path(path).name} is not an image Qt can read.")
            return False
        self.view.backdrop = image
        self.view.update()
        return True

    def clear_backdrop(self) -> None:
        self.view.backdrop = None
        self.view.update()

    def request_assets(self, *, decode=None) -> None:
        """Load sprites and the label font once, on the studio's worker."""

        if self._assets_requested or self.studio.index is None:
            return
        self._assets_requested = True
        index = self.studio.index
        documents = {target.file: self.studio.document(target.file) for target in TWEAK_TARGETS}
        documents = {path: document for path, document in documents.items() if document is not None}

        def task(stop):
            from cdmw.workers.ui_hud_canvas_assets import load_canvas_assets

            return load_canvas_assets(index, TWEAK_TARGETS, documents, stop, decode=decode)

        self.studio.run("canvas-assets", task, self._assets_loaded, self._assets_failed)

    def _assets_loaded(self, assets) -> None:
        if assets.cancelled:
            self._assets_requested = False
            return
        images = {}
        for target_id, pixels in assets.sprites.items():
            height, width = pixels.shape[:2]
            image = QImage(pixels.tobytes(), width, height, width * 4, QImage.Format.Format_RGBA8888).copy()
            if not image.isNull():
                images[target_id] = image
        self.view.images = images
        self.sprite_names = dict(assets.names)
        if assets.font:
            font_id = QFontDatabase.addApplicationFontFromData(assets.font)
            families = QFontDatabase.applicationFontFamilies(font_id) if font_id >= 0 else []
            self.view.font_family = families[0] if families else ""
        self.refresh()
        if assets.problems and not images:
            self.info.setText("Plain boxes are drawn: " + "; ".join(assets.problems[:2]))

    def _assets_failed(self, message: str) -> None:
        self._assets_requested = False
        self.info.setText(f"Sprites could not be loaded ({message}); plain boxes are drawn.")


__all__ = ["BADGE", "HudCanvasPage", "HudCanvasView"]
