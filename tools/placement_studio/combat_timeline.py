"""The Multi-Track Combat Timeline under the 3D view (Moves & Speed > Speed).

Draws `combat_tracks.CombatTracks` as lanes over seconds, with the playhead the viewport's
playback shares. Clicking empty track space seeks; clicking a bar selects it (the Inspector
shows its fields); dragging within a few pixels of a bar's edge retimes that edge and emits
`bar_retimed` once on release, with the draft edit to queue. Double-clicking a sound bar asks
to audition it. The widget holds no chart: the window rebuilds the tracks after an edit.
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPalette, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from cdmw.services.active_ui_translation import translate_active_ui_text

from .combat_tracks import TRACKS, Bar, CombatTracks, retime_edit, with_edit

LANE_HEIGHT = 20
LABEL_WIDTH = 150
EDGE_GRAB_PX = 5
_COLOURS = {
    "speed": QColor(90, 160, 230), "attack": QColor(230, 90, 80), "guard": QColor(110, 190, 120),
    "hitstop": QColor(220, 170, 70), "fx": QColor(170, 120, 220), "sockets": QColor(120, 200, 200),
    "branches": QColor(200, 200, 110),
}


class CombatTimeline(QWidget):
    seek_requested = Signal(float)
    bar_selected = Signal(object)
    #: (bar as it was, draft edit dict)
    bar_retimed = Signal(object, object)
    audition_requested = Signal(object)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("combatTimeline")
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._tracks: Optional[CombatTracks] = None
        self._playhead = 0.0
        self._selected: Optional[Bar] = None
        self._drag: Optional[tuple[Bar, str]] = None
        self._drag_preview: Optional[Bar] = None
        self.setMinimumHeight(self.sizeHint().height())
        self.setToolTip(translate_active_ui_text(
            "The move's combat events over time. Click to seek, click a bar to inspect it, drag a bar's "
            "edge to retime it, double-click a sound to play it. Timings come from the chart; what each "
            "event does in game is not proven."))

    # ── data ────────────────────────────────────────────────────────

    def set_tracks(self, tracks: Optional[CombatTracks]) -> None:
        self._tracks = tracks
        self._drag = self._drag_preview = None
        if self._selected is not None and tracks is not None:
            self._selected = next((bar for bar in tracks.bars if (bar.source, bar.item) ==
                                   (self._selected.source, self._selected.item)), None)
        else:
            self._selected = None
        self.update()

    def tracks(self) -> Optional[CombatTracks]:
        return self._tracks

    def set_playhead(self, seconds: float) -> None:
        self._playhead = max(0.0, float(seconds))
        self.update()

    def selected(self) -> Optional[Bar]:
        return self._selected

    def select(self, bar: Optional[Bar]) -> None:
        self._selected = bar
        self.update()
        self.bar_selected.emit(bar)

    # ── geometry ────────────────────────────────────────────────────

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        return QSize(600, 18 + LANE_HEIGHT * len(TRACKS) + 6)

    def _area(self) -> QRectF:
        return QRectF(LABEL_WIDTH, 16, max(10.0, self.width() - LABEL_WIDTH - 8), LANE_HEIGHT * len(TRACKS))

    def _length(self) -> float:
        return self._tracks.length if self._tracks is not None else 1.0

    def x_of(self, seconds: float) -> float:
        area = self._area()
        return area.left() + area.width() * max(0.0, min(1.0, seconds / self._length()))

    def seconds_at(self, x: float) -> float:
        area = self._area()
        return max(0.0, min(1.0, (x - area.left()) / area.width())) * self._length()

    def lane_rect(self, track: str) -> QRectF:
        index = next(i for i, (key, _label) in enumerate(TRACKS) if key == track)
        area = self._area()
        return QRectF(area.left(), area.top() + index * LANE_HEIGHT + 2, area.width(), LANE_HEIGHT - 4)

    def bar_rect(self, bar: Bar) -> QRectF:
        lane = self.lane_rect(bar.track)
        left = self.x_of(bar.begin)
        right = self.x_of(bar.end) if bar.end is not None else left + 3
        return QRectF(left, lane.top(), max(3.0, right - left), lane.height())

    def hit(self, point: QPointF) -> tuple[Optional[Bar], str]:
        """The bar under ``point`` and which part: "begin", "end" (edges) or "body"."""

        if self._tracks is None:
            return None, ""
        for bar in reversed(self._tracks.bars):
            rect = self.bar_rect(bar)
            if not rect.adjusted(-EDGE_GRAB_PX, 0, EDGE_GRAB_PX, 0).contains(point):
                continue
            if bar.begin_field and abs(point.x() - rect.left()) <= EDGE_GRAB_PX:
                return bar, "begin"
            if bar.end_field and bar.end is not None and abs(point.x() - rect.right()) <= EDGE_GRAB_PX:
                return bar, "end"
            if rect.contains(point):
                return bar, "body"
        return None, ""

    # ── paint ───────────────────────────────────────────────────────

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt override
        painter = QPainter(self)
        palette = self.palette()
        painter.fillRect(self.rect(), palette.color(QPalette.Base))
        text = palette.color(QPalette.Text)
        painter.setPen(text)
        for key, label in TRACKS:
            lane = self.lane_rect(key)
            painter.drawText(QRectF(4, lane.top(), LABEL_WIDTH - 8, lane.height()),
                             Qt.AlignVCenter | Qt.AlignLeft, translate_active_ui_text(label))
        if self._tracks is None:
            painter.drawText(self._area(), Qt.AlignCenter, translate_active_ui_text("Choose a move to see its events."))
            return
        for bar in self._tracks.bars:
            shown = self._drag_preview if (self._drag and self._drag[0] == bar and self._drag_preview) else bar
            rect = self.bar_rect(shown)
            colour = QColor(_COLOURS.get(bar.track, text))
            colour.setAlpha(200 if bar == self._selected else 140)
            painter.fillRect(rect, colour)
            if bar == self._selected:
                painter.setPen(QPen(text, 1.5))
                painter.drawRect(rect)
            if rect.width() > 30:
                painter.setPen(text)
                painter.drawText(rect.adjusted(3, 0, -2, 0), Qt.AlignVCenter | Qt.AlignLeft, bar.label)
        x = self.x_of(self._playhead)
        painter.setPen(QPen(palette.color(QPalette.Highlight), 2))
        painter.drawLine(QPointF(x, 12), QPointF(x, self._area().bottom()))

    # ── mouse ───────────────────────────────────────────────────────

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt override
        if event.button() != Qt.LeftButton:
            return
        point = event.position()
        bar, part = self.hit(point)
        if bar is None:
            if self._area().contains(point) or point.y() < self._area().top():
                self.seek_requested.emit(self.seconds_at(point.x()))
            return
        self.select(bar)
        if part in ("begin", "end"):
            self._drag = (bar, part)
            self._drag_preview = bar

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt override
        point = event.position()
        if self._drag is None:
            _bar, part = self.hit(point)
            self.setCursor(Qt.SizeHorCursor if part in ("begin", "end") else Qt.ArrowCursor)
            return
        bar, edge = self._drag
        try:
            self._drag_preview = with_edit(bar, retime_edit(bar, edge, self.seconds_at(point.x())))
        except ValueError:
            pass  # past the other edge: keep the last valid position
        self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt override
        if self._drag is None:
            return
        bar, edge = self._drag
        preview, self._drag, self._drag_preview = self._drag_preview, None, None
        if preview is None or preview == bar:
            self.update()
            return
        seconds = preview.begin if edge == "begin" else preview.end
        self.bar_retimed.emit(bar, retime_edit(bar, edge, seconds))
        self.update()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt override
        bar, _part = self.hit(event.position())
        if bar is not None and bar.is_sound:
            self.audition_requested.emit(bar)


__all__ = ["CombatTimeline"]
