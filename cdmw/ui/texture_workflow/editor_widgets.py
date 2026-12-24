from __future__ import annotations

"""Small widgets used by the standalone Textures UI."""

import math
from typing import Optional, Sequence, Tuple

from PySide6.QtCore import QEvent, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QMouseEvent, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QSizePolicy, QToolButton, QVBoxLayout, QWidget

from cdmw.ui.localization import translate_active_ui_text

class CollapsibleSection(QWidget):
    toggled = Signal(bool)

    def __init__(
        self,
        title: str,
        content_widget: QWidget,
        *,
        expanded: bool = True,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._content_widget = content_widget
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.toggle_button = QToolButton()
        self.toggle_button.setText(title)
        self.toggle_button.setCheckable(True)
        self.toggle_button.setChecked(expanded)
        self.toggle_button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.toggle_button.setArrowType(Qt.DownArrow if expanded else Qt.RightArrow)
        self.toggle_button.setObjectName("SectionToggle")
        self.toggle_button.clicked.connect(self.set_expanded)
        layout.addWidget(self.toggle_button)
        layout.addWidget(self._content_widget)
        self.set_expanded(expanded)

    def is_expanded(self) -> bool:
        return self.toggle_button.isChecked()

    def set_expanded(self, expanded: bool) -> None:
        expanded = bool(expanded)
        self.toggle_button.blockSignals(True)
        self.toggle_button.setChecked(expanded)
        self.toggle_button.blockSignals(False)
        self.toggle_button.setArrowType(Qt.DownArrow if expanded else Qt.RightArrow)
        self._content_widget.setVisible(expanded)
        self.toggled.emit(expanded)

    def least_width(self) -> int:
        """The width that cuts none of its controls, also while it is folded."""
        return max(self.minimumSizeHint().width(), self._content_widget.minimumSizeHint().width())


class TextureEditorNavigator(QWidget):
    center_requested = Signal(float, float)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._image: Optional[QImage] = None
        self._image_width = 0
        self._image_height = 0
        self._image_revision = 0
        self._viewport_rect: Optional[Tuple[float, float, float, float]] = None
        self._dragging = False
        self._last_state_key: Optional[tuple] = None
        self._scaled_pixmap: Optional[QPixmap] = None
        self._scaled_pixmap_key: Optional[tuple] = None
        self.setMinimumSize(170, 120)
        self.setMaximumHeight(180)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_state(
        self,
        image: Optional[QImage],
        *,
        image_width: int,
        image_height: int,
        viewport_rect: Optional[Tuple[float, float, float, float]],
        image_revision: int = 0,
    ) -> None:
        next_width = max(0, int(image_width))
        next_height = max(0, int(image_height))
        next_revision = int(image_revision)
        cache_key = image.cacheKey() if image is not None else 0
        state_key = (id(image) if image is not None else 0, cache_key, next_revision, next_width, next_height, viewport_rect)
        if self._last_state_key == state_key:
            return
        self._last_state_key = state_key
        if image is None or cache_key != (self._scaled_pixmap_key[1] if self._scaled_pixmap_key else 0) or next_revision != self._image_revision:
            self._scaled_pixmap = None
            self._scaled_pixmap_key = None
        self._image = image
        self._image_width = next_width
        self._image_height = next_height
        self._image_revision = next_revision
        self._viewport_rect = viewport_rect
        self.update()

    def _scaled_thumbnail_for(self, target: QRectF) -> Optional[QPixmap]:
        image = self._image
        if image is None or target.isEmpty():
            return None
        dpr = max(1.0, float(self.devicePixelRatioF()))
        tw = max(1, int(round(target.width())))
        th = max(1, int(round(target.height())))
        key = (id(image), image.cacheKey(), self._image_revision, tw, th, dpr)
        if self._scaled_pixmap is not None and self._scaled_pixmap_key == key:
            return self._scaled_pixmap
        pix = QPixmap(max(1, int(round(tw * dpr))), max(1, int(round(th * dpr))))
        pix.setDevicePixelRatio(dpr)
        pix.fill(Qt.transparent)
        pix_painter = QPainter(pix)
        try:
            pix_painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
            pix_painter.drawImage(QRectF(0.0, 0.0, float(tw), float(th)), image)
        finally:
            pix_painter.end()
        self._scaled_pixmap = pix
        self._scaled_pixmap_key = key
        return pix

    def _target_rect(self) -> QRectF:
        if self._image_width <= 0 or self._image_height <= 0:
            return QRectF()
        inner = QRectF(8.0, 8.0, max(1.0, float(self.width()) - 16.0), max(1.0, float(self.height()) - 16.0))
        scale = min(inner.width() / float(self._image_width), inner.height() / float(self._image_height))
        width = float(self._image_width) * scale
        height = float(self._image_height) * scale
        x = inner.x() + ((inner.width() - width) / 2.0)
        y = inner.y() + ((inner.height() - height) / 2.0)
        return QRectF(x, y, width, height)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        try:
            painter.fillRect(self.rect(), self.palette().color(QPalette.ColorRole.Base))
            target = self._target_rect()
            if target.isEmpty():
                painter.setPen(self.palette().color(QPalette.ColorRole.PlaceholderText))
                painter.drawText(self.rect(), Qt.AlignCenter, translate_active_ui_text("Navigator"))
                return
            painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
            painter.setPen(QPen(QColor(255, 255, 255, 18), 1))
            painter.setBrush(QColor(255, 255, 255, 6))
            painter.drawRoundedRect(target, 6, 6)
            if self._image is not None:
                thumb = self._scaled_thumbnail_for(target)
                if thumb is not None:
                    painter.drawPixmap(target, thumb, QRectF(0.0, 0.0, float(thumb.width()), float(thumb.height())))
                else:
                    painter.drawImage(target, self._image)
            else:
                painter.setPen(QColor("#8B97AA"))
                painter.drawText(target.toRect(), Qt.AlignCenter, translate_active_ui_text("No preview"))
            if self._viewport_rect is not None and self._image_width > 0 and self._image_height > 0:
                vx, vy, vw, vh = self._viewport_rect
                view = QRectF(
                    target.x() + ((vx / float(self._image_width)) * target.width()),
                    target.y() + ((vy / float(self._image_height)) * target.height()),
                    max(6.0, (vw / float(self._image_width)) * target.width()),
                    max(6.0, (vh / float(self._image_height)) * target.height()),
                )
                view = view.intersected(target)
                painter.setBrush(QColor(116, 193, 255, 30))
                painter.setPen(QPen(QColor("#74C1FF"), 1.4))
                painter.drawRoundedRect(view, 4, 4)
        finally:
            painter.end()

    def _emit_center_request(self, pos) -> None:
        target = self._target_rect()
        if target.isEmpty() or self._image_width <= 0 or self._image_height <= 0 or not target.contains(pos):
            return
        ratio_x = (float(pos.x()) - target.x()) / max(1.0, target.width())
        ratio_y = (float(pos.y()) - target.y()) / max(1.0, target.height())
        image_x = max(0.0, min(float(self._image_width), ratio_x * float(self._image_width)))
        image_y = max(0.0, min(float(self._image_height), ratio_y * float(self._image_height)))
        self.center_requested.emit(image_x, image_y)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() != Qt.LeftButton:
            return
        self._dragging = True
        self._emit_center_request(event.position())

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if self._dragging:
            self._emit_center_request(event.position())

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() == Qt.LeftButton:
            self._dragging = False


class TextureEditorRuler(QWidget):
    """Numbers the texture's own pixels along one edge of the view, in the theme's colours."""

    _TICK = 5

    def __init__(self, orientation: Qt.Orientation, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._orientation = orientation
        self._image_length = 0
        self._other_length = 0
        self._display_scale = 1.0
        self._scroll_value = 0
        self._viewport_offset = 0
        self._hover_position: Optional[int] = None
        self._guides: Tuple[int, ...] = ()
        if orientation == Qt.Horizontal:
            self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        else:
            self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        self._fit_thickness()

    def _fit_thickness(self) -> None:
        """Room for a whole number: up to four digits beside the ticks, or one line above them."""

        metrics = self.fontMetrics()
        if self._orientation == Qt.Horizontal:
            self.setFixedHeight(metrics.height() + self._TICK + 3)
        else:
            self.setFixedWidth(metrics.horizontalAdvance("8888") + self._TICK + 7)

    def changeEvent(self, event) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() in (QEvent.FontChange, QEvent.StyleChange):
            self._fit_thickness()

    def set_state(
        self,
        *,
        image_length: int,
        other_length: int,
        display_scale: float,
        scroll_value: int,
        viewport_offset: int,
        hover_position: Optional[int],
        guides: Sequence[int],
    ) -> None:
        self._image_length = max(0, int(image_length))
        self._other_length = max(0, int(other_length))
        self._display_scale = max(0.0001, float(display_scale))
        self._scroll_value = max(0, int(scroll_value))
        self._viewport_offset = int(viewport_offset)
        self._hover_position = None if hover_position is None else int(hover_position)
        self._guides = tuple(int(value) for value in guides)
        self.update()

    def _tick_step(self) -> int:
        """Whole steps of 1, 2 or 5 that leave each number room."""

        metrics = self.fontMetrics()
        room = metrics.horizontalAdvance("8888") + 24 if self._orientation == Qt.Horizontal else metrics.height() * 2.5
        desired = max(1.0, room / self._display_scale)
        magnitude = 10 ** int(math.floor(math.log10(desired)))
        return int(next(magnitude * factor for factor in (1, 2, 5, 10) if magnitude * factor >= desired))

    def visible_ticks(self) -> list[tuple[int, QRect]]:
        """Each number shown, with the place its text takes; never one that would be cut off."""

        if self._image_length <= 0:
            return []
        metrics = self.fontMetrics()
        across = self._orientation == Qt.Horizontal
        length = self.width() if across else self.height()
        step = self._tick_step()
        ticks = []
        for value in range(0, self._image_length + 1, step):
            position = self._viewport_offset + value * self._display_scale
            if not 0 <= position <= length:
                continue
            size = metrics.horizontalAdvance(str(value)) if across else metrics.height()
            start = max(0, min(int(round(position - size / 2)), length - size))
            place = (QRect(start, 1, size, metrics.height()) if across
                     else QRect(1, start, self.width() - self._TICK - 4, size))
            ticks.append((value, place))
        return ticks

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        try:
            palette = self.palette()
            ink = QColor(palette.color(QPalette.WindowText))
            line = QColor(ink)
            line.setAlpha(60)
            ink.setAlpha(165)
            if self._image_length <= 0:
                return
            across = self._orientation == Qt.Horizontal
            edge = (self.height() if across else self.width()) - 1

            def mark(position: float, reach: int) -> None:
                at = int(round(position))
                if across:
                    painter.drawLine(at, edge - reach, at, edge)
                else:
                    painter.drawLine(edge - reach, at, edge, at)

            painter.setPen(QPen(line, 1))
            start = self._viewport_offset
            end = start + self._image_length * self._display_scale
            if across:
                painter.drawLine(int(start), edge, int(round(end)), edge)
            else:
                painter.drawLine(edge, int(start), edge, int(round(end)))
            for value, place in self.visible_ticks():
                painter.setPen(QPen(line, 1))
                mark(start + value * self._display_scale, self._TICK)
                painter.setPen(QPen(ink, 1))
                painter.drawText(place, (Qt.AlignHCenter if across else Qt.AlignRight) | Qt.AlignVCenter, str(value))
            painter.setPen(QPen(palette.color(QPalette.Highlight), 1))
            for guide in self._guides:
                mark(start + guide * self._display_scale, edge)
            if self._hover_position is not None:
                painter.setPen(QPen(palette.color(QPalette.WindowText), 1))
                mark(start + self._hover_position * self._display_scale, edge)
        finally:
            painter.end()

__all__ = ["CollapsibleSection", "TextureEditorNavigator", "TextureEditorRuler"]
