"""A key timeline for the Animate panel: see the keys, scrub, drag keys to retime them.

One lane per thing being keyed (the selected bone's pose keys, the selected hand or foot's
reach keys, plus any additional keyed bones/limbs), seconds or frames along the top, the
playhead across everything, and a shaded band for each joined animation with its fade drawn
as a ramp. Clicking or dragging on empty space scrubs; dragging a key moves it to another
frame; right-clicking a key offers to remove it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence, Tuple

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QMenu, QSizePolicy, QWidget

from cdmw.services.active_ui_translation import translate_active_ui_text

from .timeline_ruler import FRAME_STEPS, SECOND_STEPS, ruler_step

FPS = 30
_DEFAULT_LABEL_WIDTH = 108
_RULER_HEIGHT = 18
_LANE_HEIGHT = 22
_HIT_PIXELS = 7


def _seconds_text(seconds: float) -> str:
    return f"{round(seconds, 2):g} s"


@dataclass(frozen=True)
class Lane:
    #: What the tab calls the lane back by, e.g. "pose" or "reach".
    key: str
    label: str
    frames: Tuple[int, ...] = ()
    #: Frames drawn filled: a pinned reach key.
    filled: Tuple[int, ...] = ()


@dataclass(frozen=True)
class Band:
    """A joined animation: where it starts, how long it fades in, where it ends (frames)."""

    start: float
    fade: float
    end: float
    label: str = ""


class KeyTimeline(QWidget):
    seek_requested = Signal(float)
    scrub_state_changed = Signal(bool)
    #: lane key, from frame, to frame
    key_moved = Signal(str, int, int)
    #: lane key, frame
    key_removed = Signal(str, int)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._last_frame = 0
        self._playhead = 0.0
        self._lanes: List[Lane] = []
        self._bands: List[Band] = []
        self._drag: Optional[Tuple[str, int]] = None
        self._drag_to: Optional[int] = None
        self._scrubbing = False
        self._pending_seek_frame: Optional[float] = None
        self._last_scrub_frame: Optional[float] = None
        self._label_width = _DEFAULT_LABEL_WIDTH
        self._zoom = 1.0
        self._scroll_seconds = 0.0
        self._time_unit = "seconds"
        self._scrub_timer = QTimer(self)
        self._scrub_timer.setSingleShot(True)
        self._scrub_timer.setInterval(16)
        self._scrub_timer.timeout.connect(self._flush_scrub_seek)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setMinimumHeight(46)
        self.setMaximumHeight(106)
        self.setToolTip(translate_active_ui_text(
            "Click or drag to move the playhead. Drag a key to move it to another moment; "
            "right-click a key to remove it."))

    # ── what to show ────────────────────────────────────────────────

    def set_label_width(self, width: int) -> None:
        self._label_width = max(72, int(width))
        self.update()

    def set_view(self, zoom: float, scroll_seconds: float, time_unit: str = "seconds") -> None:
        self._zoom = max(1.0, float(zoom))
        self._scroll_seconds = max(0.0, float(scroll_seconds))
        self._time_unit = "frames" if time_unit == "frames" else "seconds"
        self.update()

    def set_length(self, last_frame: int) -> None:
        self._last_frame = max(0, int(last_frame))
        self.update()

    def set_playhead(self, frame: float) -> None:
        if abs(frame - self._playhead) > 1e-6:
            self._playhead = float(frame)
            self.update()

    def set_lanes(self, lanes: Iterable[Lane]) -> None:
        self._lanes = list(lanes)
        self.setMaximumHeight(max(106, min(220, self.sizeHint().height())))
        self.updateGeometry()
        self.update()

    def set_bands(self, bands: Iterable[Band]) -> None:
        self._bands = list(bands)
        self.update()

    def lanes(self) -> Sequence[Lane]:
        return tuple(self._lanes)

    def sizeHint(self) -> QSize:
        return QSize(420, _RULER_HEIGHT + _LANE_HEIGHT * max(1, len(self._lanes)) + 6)

    def minimumSizeHint(self) -> QSize:
        return QSize(200, self.sizeHint().height())

    # ── geometry ────────────────────────────────────────────────────

    def _track_rect(self) -> QRectF:
        return QRectF(self._label_width, 0, max(1.0, self.width() - self._label_width - 8), self.height())

    def _visible_frame_window(self) -> tuple[float, float]:
        total = float(max(1, self._last_frame))
        span = max(1e-6, total / max(1.0, self._zoom))
        start = max(0.0, min(max(0.0, total - span), self._scroll_seconds * FPS))
        return start, span

    def x_of(self, frame: float) -> float:
        rect = self._track_rect()
        start, span = self._visible_frame_window()
        return rect.left() + rect.width() * min(1.0, max(0.0, (frame - start) / span))

    def frame_at(self, x: float) -> int:
        rect = self._track_rect()
        start, span = self._visible_frame_window()
        t = (x - rect.left()) / rect.width()
        return int(round(start + min(1.0, max(0.0, t)) * span))

    def _lane_at(self, y: float) -> Optional[int]:
        index = int((y - _RULER_HEIGHT) // _LANE_HEIGHT)
        return index if 0 <= index < len(self._lanes) else None

    def _lane_centre(self, index: int) -> float:
        return _RULER_HEIGHT + _LANE_HEIGHT * index + _LANE_HEIGHT / 2

    def key_at(self, point: QPointF) -> Optional[Tuple[str, int]]:
        """The key under `point`, as `(lane key, frame)`."""

        index = self._lane_at(point.y())
        if index is None:
            return None
        lane = self._lanes[index]
        start_f, span_f = self._visible_frame_window()
        end_f = start_f + span_f
        best = None
        for frame in lane.frames:
            if not (start_f - 1.0 <= frame <= end_f + 1.0):
                continue
            distance = abs(self.x_of(frame) - point.x())
            if distance <= _HIT_PIXELS and (best is None or distance < best[0]):
                best = (distance, frame)
        return (lane.key, best[1]) if best is not None else None

    # ── drawing ─────────────────────────────────────────────────────

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        palette = self.palette()
        base = palette.base().color()
        text = palette.text().color()
        mid = palette.mid().color()
        accent = palette.highlight().color()
        painter.fillRect(self.rect(), base)
        rect = self._track_rect()
        start_f, span_f = self._visible_frame_window()
        end_f = start_f + span_f

        # Joined animations: a band, its fade drawn as a ramp up to full height.
        for band in self._bands:
            left, fade, right = self.x_of(band.start), self.x_of(band.start + band.fade), self.x_of(band.end)
            shade = QColor(accent)
            shade.setAlpha(40)
            path = QPainterPath()
            path.moveTo(left, self.height())
            path.lineTo(fade, _RULER_HEIGHT)
            path.lineTo(right, _RULER_HEIGHT)
            path.lineTo(right, self.height())
            path.closeSubpath()
            painter.fillPath(path, shade)
            if band.label:
                painter.setPen(text)
                painter.drawText(QRectF(fade + 3, 1, max(0.0, right - fade - 6), _RULER_HEIGHT - 2),
                                 Qt.AlignLeft | Qt.AlignVCenter, band.label)

        # The ruler: seconds or frames aligned with the visible window.
        painter.setPen(QPen(mid, 1))
        painter.drawLine(QPointF(rect.left(), _RULER_HEIGHT - 0.5), QPointF(rect.right(), _RULER_HEIGHT - 0.5))
        seconds_span = span_f / FPS
        fm = painter.fontMetrics()
        # Where the last mark's name ends: the name of the mark at the edge is moved in, and must not lie over it.
        named_to = 0.0
        if self._time_unit == "frames":
            step_f = ruler_step(FRAME_STEPS, span_f, end_f, rect.width(), fm.horizontalAdvance,
                                lambda frame: f"{int(frame)}f")
            f = int(start_f // step_f) * step_f
            while f <= end_f + 1e-6:
                if f >= start_f - 1e-6:
                    x = self.x_of(f)
                    painter.setPen(QPen(mid, 1))
                    painter.drawLine(QPointF(x, _RULER_HEIGHT - 6), QPointF(x, self.height()))
                    painter.setPen(text)
                    tick_text = f"{f}f"
                    tw = fm.horizontalAdvance(tick_text)
                    draw_x = max(rect.left(), min(x + 2, rect.right() - tw))
                    if draw_x >= named_to:
                        painter.drawText(QPointF(draw_x, _RULER_HEIGHT - 6), tick_text)
                        named_to = draw_x + tw + 4
                f += step_f
        else:
            step = ruler_step(SECOND_STEPS, seconds_span, end_f / FPS, rect.width(), fm.horizontalAdvance,
                              _seconds_text)
            fine = step == 1.0 and rect.width() / max(seconds_span, 1e-6) >= 120
            start_s, end_s = start_f / FPS, end_f / FPS
            t = int(start_s / step) * step
            while t <= end_s + 1e-9:
                if t >= start_s - 1e-9:
                    x = self.x_of(t * FPS)
                    painter.setPen(QPen(mid, 1))
                    painter.drawLine(QPointF(x, _RULER_HEIGHT - 6), QPointF(x, self.height()))
                    if not self._bands or not any(
                        self.x_of(b.start + b.fade) <= x <= self.x_of(b.end) for b in self._bands
                    ):
                        painter.setPen(text)
                        tick_text = _seconds_text(t)
                        tw = fm.horizontalAdvance(tick_text)
                        draw_x = max(rect.left(), min(x + 2, rect.right() - tw))
                        if draw_x >= named_to:
                            painter.drawText(QPointF(draw_x, _RULER_HEIGHT - 6), tick_text)
                            named_to = draw_x + tw + 4
                if fine:
                    for tenth in range(1, 10):
                        sub = t + tenth / 10.0
                        if start_s <= sub <= end_s:
                            xs = self.x_of(sub * FPS)
                            painter.drawLine(QPointF(xs, _RULER_HEIGHT - 3), QPointF(xs, _RULER_HEIGHT - 1))
                t += step

        # Lanes and their keys.
        for index, lane in enumerate(self._lanes):
            centre = self._lane_centre(index)
            painter.setPen(QPen(mid, 1, Qt.DotLine))
            painter.drawLine(QPointF(rect.left(), centre), QPointF(rect.right(), centre))
            painter.setPen(text)
            painter.drawText(QRectF(4, centre - _LANE_HEIGHT / 2, self._label_width - 8, _LANE_HEIGHT),
                             Qt.AlignLeft | Qt.AlignVCenter,
                             painter.fontMetrics().elidedText(lane.label, Qt.ElideRight, self._label_width - 8))
            for frame in lane.frames:
                dragging = self._drag == (lane.key, frame) and self._drag_to is not None
                shown = self._drag_to if dragging else frame
                if not (start_f - 1.0 <= shown <= end_f + 1.0):
                    continue
                self._draw_key(painter, self.x_of(shown), centre, frame in lane.filled, accent, text,
                               ghost=False)
                if dragging and shown != frame:
                    self._draw_key(painter, self.x_of(frame), centre, frame in lane.filled, accent, text,
                                   ghost=True)

        # The playhead over everything.
        if start_f <= self._playhead <= end_f:
            x = self.x_of(self._playhead)
            painter.setPen(QPen(accent, 2))
            painter.drawLine(QPointF(x, 0), QPointF(x, self.height()))
        painter.end()

    @staticmethod
    def _draw_key(painter: QPainter, x: float, y: float, filled: bool, accent: QColor, outline: QColor,
                  *, ghost: bool) -> None:
        size = 5.5
        diamond = QPolygonF([QPointF(x, y - size), QPointF(x + size, y), QPointF(x, y + size),
                             QPointF(x - size, y)])
        colour = QColor(accent)
        if ghost:
            colour.setAlpha(70)
        painter.setPen(QPen(outline if not ghost else colour, 1))
        painter.setBrush(colour if filled or not ghost else Qt.NoBrush)
        if not filled and not ghost:
            painter.setBrush(QColor(accent.red(), accent.green(), accent.blue(), 110))
        painter.drawPolygon(diamond)

    # ── input ───────────────────────────────────────────────────────

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt override
        point = event.position()
        if point.x() < self._label_width:
            return
        hit = self.key_at(point)
        if event.button() == Qt.RightButton:
            if hit is not None:
                menu = QMenu(self)
                remove = menu.addAction(translate_active_ui_text("Remove this key"))
                if menu.exec(event.globalPosition().toPoint()) is remove:
                    self.key_removed.emit(*hit)
            return
        if event.button() != Qt.LeftButton:
            return
        if hit is not None:
            self._drag, self._drag_to = hit, hit[1]
        else:
            frame = float(self.frame_at(point.x()))
            self._scrubbing = True
            self._last_scrub_frame = frame
            self._pending_seek_frame = None
            self._scrub_timer.stop()
            self.scrub_state_changed.emit(True)
            self.seek_requested.emit(frame)
        self.update()

    def _flush_scrub_seek(self) -> None:
        frame, self._pending_seek_frame = self._pending_seek_frame, None
        if frame is not None:
            self.seek_requested.emit(frame)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt override
        point = event.position()
        if self._drag is not None:
            frame = self.frame_at(point.x())
            if frame != self._drag_to:
                self._drag_to = frame
                self.update()
        elif self._scrubbing:
            frame = float(self.frame_at(point.x()))
            if self._last_scrub_frame is None or abs(frame - self._last_scrub_frame) > 1e-6:
                self._last_scrub_frame = frame
                self._pending_seek_frame = frame
                if not self._scrub_timer.isActive():
                    self._scrub_timer.start()
        else:
            self.setCursor(Qt.SizeHorCursor if self.key_at(point) is not None else Qt.ArrowCursor)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt override
        if self._drag is not None:
            (lane, frame), to = self._drag, self._drag_to
            self._drag = self._drag_to = None
            if to is not None and to != frame:
                self.key_moved.emit(lane, frame, to)
            else:
                self.seek_requested.emit(float(frame))
            self.update()
        was_scrubbing = self._scrubbing
        self._scrub_timer.stop()
        self._flush_scrub_seek()
        self._scrubbing = False
        self._last_scrub_frame = None
        if was_scrubbing:
            self.scrub_state_changed.emit(False)


__all__ = ["Band", "KeyTimeline", "Lane"]
