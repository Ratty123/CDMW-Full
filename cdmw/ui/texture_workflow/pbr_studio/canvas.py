"""Interactive 2D PBR canvas widget with zoom, pan, UV hover cursor, and left-drag painting."""

from __future__ import annotations

from typing import Optional

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QMouseEvent, QPainter, QPaintEvent, QPalette, QPen, QWheelEvent
from PySide6.QtWidgets import QWidget


class PbrStudioCanvas(QWidget):
    """Zoomable/pannable 2D PBR preview canvas emitting normalized UV stroke points."""

    stroke_started = Signal(float, float)
    stroke_moved = Signal(float, float)
    stroke_finished = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setMinimumSize(280, 280)
        self._image = QImage()
        self._zoom: float = 1.0
        self._pan = QPointF(0.0, 0.0)
        self._painting = False
        self._panning = False
        self._last_pos = QPointF()
        self._hover_pos: Optional[QPointF] = None
        self._brush_radius_px: float = 14.0

    def set_image_rgba8(self, rgba: np.ndarray) -> None:
        arr = np.ascontiguousarray(rgba, dtype=np.uint8)
        h, w = int(arr.shape[0]), int(arr.shape[1])
        self._image = QImage(arr.data, w, h, w * 4, QImage.Format_RGBA8888).copy()
        self.update()

    def set_image_region(self, x: int, y: int, rgba: np.ndarray) -> None:
        """Replace one part of the shown picture, which is all a brush dab changes."""
        arr = np.ascontiguousarray(rgba, dtype=np.uint8)
        height, width = arr.shape[:2]
        painter = QPainter(self._image)
        try:
            painter.setCompositionMode(QPainter.CompositionMode_Source)
            painter.drawImage(x, y, QImage(arr.data, width, height, width * 4, QImage.Format_RGBA8888))
        finally:
            painter.end()
        self.update()

    def set_brush_radius(self, radius_px: float) -> None:
        self._brush_radius_px = max(1.0, float(radius_px))
        self.update()

    def reset_view(self) -> None:
        self._zoom = 1.0
        self._pan = QPointF(0.0, 0.0)
        self.update()

    def _target_rect(self) -> QRectF:
        if self._image.isNull():
            return QRectF()
        iw = float(self._image.width())
        ih = float(self._image.height())
        vw = max(1.0, float(self.width()) - 24.0)
        vh = max(1.0, float(self.height()) - 24.0)
        base_scale = min(vw / iw, vh / ih)
        scale = base_scale * self._zoom
        dw = iw * scale
        dh = ih * scale
        cx = self.width() * 0.5 + self._pan.x()
        cy = self.height() * 0.5 + self._pan.y()
        return QRectF(cx - dw * 0.5, cy - dh * 0.5, dw, dh)

    def _pos_to_uv(self, pos: QPointF) -> Optional[tuple[float, float]]:
        rect = self._target_rect()
        if rect.isEmpty():
            return None
        u = max(0.0, min(1.0, (pos.x() - rect.left()) / rect.width()))
        v = max(0.0, min(1.0, (pos.y() - rect.top()) / rect.height()))
        return (u, v)

    def paintEvent(self, _event: QPaintEvent) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        try:
            palette = self.palette()
            painter.fillRect(self.rect(), palette.color(QPalette.ColorRole.Base))
            rect = self._target_rect()
            if not rect.isEmpty():
                painter.fillRect(rect, palette.color(QPalette.ColorRole.AlternateBase))
                painter.setRenderHint(QPainter.SmoothPixmapTransform, self._zoom < 2.0)
                painter.drawImage(rect, self._image)
                painter.setPen(QPen(palette.color(QPalette.ColorRole.Mid), 1.0))
                painter.drawRect(rect)
                if self._hover_pos is not None and rect.contains(self._hover_pos):
                    tex_scale = rect.width() / max(1.0, float(self._image.width()))
                    r_px = max(2.0, self._brush_radius_px * tex_scale)
                    painter.setPen(QPen(QColor(255, 220, 125, 220), 1.5))
                    painter.drawEllipse(self._hover_pos, r_px, r_px)
        finally:
            painter.end()

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802 - Qt API
        delta = event.angleDelta().y()
        if delta != 0:
            factor = 1.15 if delta > 0 else 1.0 / 1.15
            self._zoom = max(0.25, min(16.0, self._zoom * factor))
            self.update()
        event.accept()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt API
        pos = event.position()
        self._hover_pos = pos
        if event.button() in (Qt.MiddleButton, Qt.RightButton):
            self._panning = True
            self._last_pos = pos
            event.accept()
            return
        if event.button() == Qt.LeftButton:
            uv = self._pos_to_uv(pos)
            if uv is not None:
                self._painting = True
                self.stroke_started.emit(uv[0], uv[1])
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt API
        pos = event.position()
        self._hover_pos = pos
        if self._panning:
            delta = pos - self._last_pos
            self._pan += delta
            self._last_pos = pos
            self.update()
            event.accept()
            return
        if self._painting:
            uv = self._pos_to_uv(pos)
            if uv is not None:
                self.stroke_moved.emit(uv[0], uv[1])
            event.accept()
            return
        self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt API
        if event.button() in (Qt.MiddleButton, Qt.RightButton) and self._panning:
            self._panning = False
            event.accept()
            return
        if event.button() == Qt.LeftButton and self._painting:
            self._painting = False
            self.stroke_finished.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)
