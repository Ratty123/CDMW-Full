"""The Unified Combat Timeline under the 3D view & inspector (`Moves & Animation`).

Draws `combat_tracks.CombatTracks` as collapsible grouped lanes over seconds or 30 fps
frames, sharing one playhead and zoom/pan viewport with `KeyTimeline`.
- Clicking empty space seeks.
- Clicking a group header collapses/expands that track group.
- Clicking a bar selects it (loading the Friendly Event Inspector).
- Dragging a bar's edge retimes that edge (`bar_retimed`); dragging a bar's body >= 4 px
  slides the bar horizontally while preserving its duration (`bar_slid`).
- Ctrl+Wheel zooms around cursor; Shift+Wheel or horizontal wheel pans.
- Double-clicking a sound bar auditions it.
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPalette, QPen, QPolygonF, QWheelEvent
from PySide6.QtWidgets import QSizePolicy, QToolTip, QWidget

from cdmw.services.active_ui_translation import translate_active_ui_text

from .combat_tracks import TRACK_GROUPS, TRACKS, Bar, CombatTracks, retime_edit, slide_edits, with_edit
from .timeline_ruler import FRAME_STEPS, SECOND_STEPS, ruler_step

FPS = 30.0
LANE_HEIGHT = 20
GROUP_HEADER_HEIGHT = 18
RULER_HEIGHT = 20
LABEL_WIDTH = 150
EDGE_GRAB_PX = 5
_SLIDE_THRESHOLD_PX = 4.0

_COLOURS = {
    "speed": QColor(90, 160, 230),
    "attack": QColor(230, 90, 80),
    "guard": QColor(110, 190, 120),
    "hitstop": QColor(220, 170, 70),
    "sounds": QColor(85, 195, 225),
    "fx": QColor(170, 120, 220),
    "sockets": QColor(120, 200, 200),
    "branches": QColor(200, 200, 110),
    "motion_fx": QColor(220, 130, 185),
    "arrays": QColor(145, 170, 205),
    "misc": QColor(150, 155, 165),
}
_TRACK_LABELS = dict(TRACKS)


def _seconds_text(seconds: float) -> str:
    return f"{round(seconds, 2):g}s"


class CombatTimeline(QWidget):
    seek_requested = Signal(float)
    bar_selected = Signal(object)
    #: (bar as it was, draft edit dict)
    bar_retimed = Signal(object, object)
    #: (bar as it was, tuple of draft edit dicts)
    bar_slid = Signal(object, object)
    audition_requested = Signal(object)
    #: (zoom, scroll_seconds, time_unit)
    view_changed = Signal(float, float, str)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("combatTimeline")
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._tracks: Optional[CombatTracks] = None
        self._playhead = 0.0
        self._selected: Optional[Bar] = None
        #: (bar, part, press_x, orig_begin)
        self._drag: Optional[tuple[Bar, str, float, float]] = None
        self._drag_preview: Optional[Bar] = None
        self._drag_moved = False
        self._collapsed_groups: set[str] = set()
        # True by default for standalone callers; PlacementStudioWindow toggles False to auto-hide empty lanes.
        self._show_empty_lanes = True
        self._zoom = 1.0
        self._scroll_seconds = 0.0
        self._time_unit = "seconds"
        self._bar_sublanes: dict[tuple[str, int, str, float], int] = {}
        self._track_subcounts: dict[str, int] = {key: 1 for key, _label in TRACKS}
        self._visible_rows_cache: list[tuple[str, str, str]] = []
        self._recompute_sublanes()
        self.setMinimumHeight(self.sizeHint().height())
        self.setToolTip(translate_active_ui_text(
            "The move's combat events over time. Click to seek, click a bar to inspect it, drag a bar's "
            "edge to retime or drag its body to slide it, double-click a sound to play it. Ctrl+Wheel zooms."))

    # ── data & view state ───────────────────────────────────────────

    def set_tracks(self, tracks: Optional[CombatTracks]) -> None:
        prev_tracks = self._tracks
        self._tracks = tracks
        self._drag = self._drag_preview = None
        self._drag_moved = False
        if (
            self._selected is not None
            and tracks is not None
            and prev_tracks is not None
            and tracks.animation == prev_tracks.animation
            and tracks.clip == prev_tracks.clip
        ):
            matched = self._same_bar(self._selected, tracks, prev_tracks)
            self._selected = matched
        else:
            self._selected = None
        self._clamp_scroll()
        self._recompute_sublanes()
        self._refresh_height()
        self.view_changed.emit(self._zoom, self._scroll_seconds, self._time_unit)

    def set_show_empty_lanes(self, show: bool) -> None:
        show = bool(show)
        if self._show_empty_lanes == show:
            return
        self._show_empty_lanes = show
        self._recompute_sublanes()
        self._refresh_height()

    def show_empty_lanes(self) -> bool:
        return self._show_empty_lanes

    def toggle_group(self, group_key: str) -> None:
        if group_key in self._collapsed_groups:
            self._collapsed_groups.discard(group_key)
        else:
            self._collapsed_groups.add(group_key)
        self._recompute_sublanes()
        self._refresh_height()

    def collapsed_groups(self) -> frozenset[str]:
        return frozenset(self._collapsed_groups)

    def zoom(self) -> float:
        return self._zoom

    def scroll_seconds(self) -> float:
        return self._scroll_seconds

    def time_unit(self) -> str:
        return self._time_unit

    def set_zoom(self, zoom: float, *, anchor_seconds: Optional[float] = None) -> None:
        new_zoom = max(1.0, min(20.0, float(zoom)))
        if abs(new_zoom - self._zoom) < 1e-6:
            return
        length = self._length()
        if anchor_seconds is not None and self._zoom > 0:
            old_span = length / self._zoom
            frac = max(0.0, min(1.0, (anchor_seconds - self._scroll_seconds) / max(1e-6, old_span)))
            new_span = length / new_zoom
            self._scroll_seconds = anchor_seconds - frac * new_span
        self._zoom = new_zoom
        self._clamp_scroll()
        self.update()
        self.view_changed.emit(self._zoom, self._scroll_seconds, self._time_unit)

    def set_scroll_seconds(self, seconds: float) -> None:
        old = self._scroll_seconds
        self._scroll_seconds = float(seconds)
        self._clamp_scroll()
        if abs(self._scroll_seconds - old) > 1e-6:
            self.update()
            self.view_changed.emit(self._zoom, self._scroll_seconds, self._time_unit)

    def set_time_unit(self, unit: str) -> None:
        unit = "frames" if unit == "frames" else "seconds"
        if self._time_unit == unit:
            return
        self._time_unit = unit
        self.update()
        self.view_changed.emit(self._zoom, self._scroll_seconds, self._time_unit)

    def visible_span(self) -> float:
        return self._length() / max(1.0, self._zoom)

    def follow(self, edits) -> None:
        """Move the selection to where ``edits`` leave its bar, for the `set_tracks` that comes next."""

        bar = self._selected
        if bar is None:
            return
        own = [edit for edit in edits
               if edit.get("animation") == bar.animation and edit.get("event", edit.get("item")) == bar.item]
        self._selected = with_edit(bar, own)

    @staticmethod
    def _same_bar(bar: Bar, tracks: CombatTracks, before: CombatTracks) -> Optional[Bar]:
        """``bar`` in rebuilt ``tracks``: events are numbered by their start, so one that moved past
        another has a new number."""

        alike = [other for other in tracks.bars
                 if (other.source, other.kind, other.label) == (bar.source, bar.kind, bar.label)]
        if alike and (len(tracks.bars) >= len(before.bars) or any(other.begin == bar.begin for other in alike)):
            return min(alike, key=lambda other: (abs(other.begin - bar.begin), abs(other.item - bar.item)))
        if len(tracks.bars) == len(before.bars):
            return next((other for other in tracks.bars
                         if (other.source, other.item, other.kind) == (bar.source, bar.item, bar.kind)), None)
        return None

    def _clamp_scroll(self) -> None:
        max_scroll = max(0.0, self._length() - self.visible_span())
        self._scroll_seconds = max(0.0, min(max_scroll, self._scroll_seconds))

    def _refresh_height(self) -> None:
        hint_h = self.sizeHint().height()
        self.setMinimumHeight(hint_h)
        self.updateGeometry()
        self.update()

    def _recompute_sublanes(self) -> None:
        sublanes: dict[tuple[str, int, str, float], int] = {}
        counts: dict[str, int] = {key: 1 for key, _label in TRACKS}
        non_empty: set[str] = set()
        if self._tracks is not None:
            by_track: dict[str, list[Bar]] = {key: [] for key, _label in TRACKS}
            for bar in self._tracks.bars:
                if bar.track in by_track:
                    by_track[bar.track].append(bar)
                    non_empty.add(bar.track)
            length = self._length()
            eps = max(1e-4, length * 0.004)
            for key, bars in by_track.items():
                ends: list[float] = []
                for bar in sorted(bars, key=lambda b: (b.begin, b.end if b.end is not None else b.begin)):
                    b_end = bar.end if bar.end is not None else bar.begin + eps
                    slot = next((idx for idx, last_end in enumerate(ends) if bar.begin >= last_end - 1e-6), None)
                    if slot is None:
                        slot = len(ends)
                        ends.append(b_end)
                    else:
                        ends[slot] = max(ends[slot], b_end)
                    sublanes[self._bar_key(bar)] = slot
                counts[key] = max(1, len(ends))
        self._bar_sublanes = sublanes
        self._track_subcounts = counts

        rows: list[tuple[str, str, str]] = []
        for group_key, group_label, track_keys in TRACK_GROUPS:
            if self._show_empty_lanes or self._tracks is None:
                shown_tracks = list(track_keys)
            else:
                shown_tracks = [k for k in track_keys if k in non_empty]
            if not shown_tracks and group_key not in self._collapsed_groups:
                continue
            rows.append(("group", group_key, group_label))
            if group_key not in self._collapsed_groups:
                for key in shown_tracks:
                    rows.append(("track", key, _TRACK_LABELS.get(key, key)))
        self._visible_rows_cache = rows

    @staticmethod
    def _bar_key(bar: Bar) -> tuple[str, int, str]:
        return (bar.source, bar.item, bar.track)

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

    def _total_lanes_height(self) -> float:
        total = 0.0
        counts = self._track_subcounts
        for kind, key, _label in self._visible_rows_cache:
            if kind == "group":
                total += GROUP_HEADER_HEIGHT
            else:
                total += max(1, counts.get(key, 1)) * LANE_HEIGHT
        return max(float(LANE_HEIGHT), total)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        return QSize(600, int(RULER_HEIGHT + 2 + self._total_lanes_height() + 6))

    def _area(self) -> QRectF:
        return QRectF(LABEL_WIDTH, RULER_HEIGHT, max(10.0, self.width() - LABEL_WIDTH - 8),
                      self._total_lanes_height())

    def _length(self) -> float:
        return self._tracks.length if self._tracks is not None else 1.0

    def x_of(self, seconds: float) -> float:
        area = self._area()
        span = max(1e-6, self.visible_span())
        ratio = (seconds - self._scroll_seconds) / span
        return area.left() + area.width() * max(0.0, min(1.0, ratio))

    def seconds_at(self, x: float) -> float:
        area = self._area()
        ratio = max(0.0, min(1.0, (x - area.left()) / max(1.0, area.width())))
        return max(0.0, min(self._length(), self._scroll_seconds + ratio * self.visible_span()))

    def _row_rects(self) -> list[tuple[str, str, str, QRectF]]:
        area = self._area()
        y = area.top()
        out: list[tuple[str, str, str, QRectF]] = []
        counts = self._track_subcounts
        for kind, key, label in self._visible_rows_cache:
            h = GROUP_HEADER_HEIGHT if kind == "group" else max(1, counts.get(key, 1)) * LANE_HEIGHT
            out.append((kind, key, label, QRectF(area.left(), y, area.width(), h)))
            y += h
        return out

    def lane_rect(self, track: str) -> QRectF:
        for kind, key, _label, rect in self._row_rects():
            if kind == "track" and key == track:
                return rect.adjusted(0, 2, 0, -2)
        area = self._area()
        return QRectF(area.left(), area.top(), area.width(), LANE_HEIGHT - 4)

    def _track_visible(self, track: str) -> bool:
        return any(kind == "track" and key == track for kind, key, _label in self._visible_rows_cache)

    def bar_rect(self, bar: Bar) -> QRectF:
        lane = self.lane_rect(bar.track)
        sub_idx = self._bar_sublanes.get(self._bar_key(bar), 0)
        sub_h = max(10.0, LANE_HEIGHT - 4)
        top = lane.top() + sub_idx * LANE_HEIGHT
        left = self.x_of(bar.begin)
        right = self.x_of(bar.end) if bar.end is not None else left + 3
        return QRectF(left, top, max(3.0, right - left), sub_h)

    def _group_at(self, point: QPointF) -> Optional[str]:
        for kind, key, _label, rect in self._row_rects():
            if kind == "group":
                full = QRectF(0.0, rect.top(), self.width(), rect.height())
                if full.contains(point):
                    return key
        return None

    def hit(self, point: QPointF) -> tuple[Optional[Bar], str]:
        """The bar under ``point`` and which part: "begin", "end" (edges) or "body"."""

        if self._tracks is None:
            return None, ""
        start_s = self._scroll_seconds
        end_s = start_s + self.visible_span()
        for bar in reversed(self._tracks.bars):
            if not self._track_visible(bar.track):
                continue
            bar_end = bar.end if bar.end is not None else bar.begin
            if bar_end < start_s and bar.begin < start_s:
                continue
            if bar.begin > end_s:
                continue
            rect = self.bar_rect(bar)
            edge = (
                min(float(EDGE_GRAB_PX), max(1.0, rect.width() / 4.0))
                if (bar.begin_field and bar.end_field and bar.end is not None)
                else float(EDGE_GRAB_PX)
            )
            if not rect.adjusted(-edge, 0, edge, 0).contains(point):
                continue
            if bar.begin_field and bar.begin >= start_s - 1e-6 and abs(point.x() - rect.left()) <= edge:
                return bar, "begin"
            # An end past the timeline is held where the bar leaves it, so it can be pulled back in.
            end_shown = bar.end is not None and min(bar.end, self._length()) <= end_s + 1e-6
            if bar.end_field and end_shown and abs(point.x() - rect.right()) <= edge:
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
        area = self._area()
        ruler_color = QColor(text)
        ruler_color.setAlpha(135)
        grid_color = QColor(palette.color(QPalette.Mid))
        grid_color.setAlpha(60)
        group_bg = QColor(palette.color(QPalette.Mid))
        group_bg.setAlpha(35)

        span = self.visible_span()
        start_s = self._scroll_seconds
        end_s = start_s + span
        fm = painter.fontMetrics()
        named_to = 0.0
        if self._time_unit == "frames":
            step_f = ruler_step(FRAME_STEPS, span * FPS, end_s * FPS, area.width(), fm.horizontalAdvance,
                                lambda frame: f"{int(frame)}f")
            f = int(start_s * FPS // step_f) * step_f
            while f / FPS <= end_s + 1e-6:
                t = f / FPS
                if t >= start_s - 1e-6:
                    tx = self.x_of(t)
                    painter.setPen(QPen(grid_color, 1))
                    painter.drawLine(QPointF(tx, area.top()), QPointF(tx, area.bottom()))
                    painter.setPen(ruler_color)
                    painter.drawLine(QPointF(tx, area.top() - 4), QPointF(tx, area.top()))
                    tick_text = f"{f}f"
                    tw = fm.horizontalAdvance(tick_text)
                    draw_x = max(area.left(), min(tx + 2, area.right() - tw))
                    # The name at the right edge is moved in; it is left out where it would lie over the one before it.
                    if draw_x >= named_to:
                        painter.drawText(QRectF(draw_x, 1, tw + 2, area.top() - 4),
                                         Qt.AlignLeft | Qt.AlignVCenter, tick_text)
                        named_to = draw_x + tw + 4
                f += step_f
        else:
            step = ruler_step(SECOND_STEPS, span, end_s, area.width(), fm.horizontalAdvance, _seconds_text)
            t = int(start_s / step) * step
            while t <= end_s + 1e-6:
                if t >= start_s - 1e-6:
                    tx = self.x_of(t)
                    painter.setPen(QPen(grid_color, 1))
                    painter.drawLine(QPointF(tx, area.top()), QPointF(tx, area.bottom()))
                    painter.setPen(ruler_color)
                    painter.drawLine(QPointF(tx, area.top() - 4), QPointF(tx, area.top()))
                    tick_text = _seconds_text(t)
                    tw = fm.horizontalAdvance(tick_text)
                    draw_x = max(area.left(), min(tx + 2, area.right() - tw))
                    # The name at the right edge is moved in; it is left out where it would lie over the one before it.
                    if draw_x >= named_to:
                        painter.drawText(QRectF(draw_x, 1, tw + 2, area.top() - 4),
                                         Qt.AlignLeft | Qt.AlignVCenter, tick_text)
                        named_to = draw_x + tw + 4
                t += step

        for kind, key, label, rect in self._row_rects():
            if kind == "group":
                painter.fillRect(QRectF(0.0, rect.top(), self.width(), rect.height()), group_bg)
                chevron = "▸" if key in self._collapsed_groups else "▾"
                painter.setPen(ruler_color)
                painter.drawText(QRectF(4, rect.top(), LABEL_WIDTH + 60, rect.height()),
                                 Qt.AlignVCenter | Qt.AlignLeft,
                                 f"{chevron} {translate_active_ui_text(label)}")
            else:
                painter.setPen(text)
                painter.drawText(QRectF(12, rect.top(), LABEL_WIDTH - 16, rect.height()),
                                 Qt.AlignVCenter | Qt.AlignLeft, translate_active_ui_text(label))

        if self._tracks is None:
            painter.setPen(text)
            painter.drawText(area, Qt.AlignCenter, translate_active_ui_text("Choose a move to see its events."))
            return

        for bar in self._tracks.bars:
            if not self._track_visible(bar.track):
                continue
            shown = self._drag_preview if (self._drag and self._drag[0] == bar and self._drag_preview) else bar
            if (shown.end if shown.end is not None else shown.begin) < start_s and shown.begin < start_s:
                continue
            if shown.begin > end_s:
                continue
            rect = self.bar_rect(shown)
            if bar.track == "guard" and "parry" in bar.label.casefold():
                colour = QColor(70, 210, 175)
            else:
                colour = QColor(_COLOURS.get(bar.track, text))
            colour.setAlpha(210 if bar == self._selected else 155)
            painter.fillRect(rect, colour)
            if bar == self._selected:
                painter.setPen(QPen(text, 1.5))
                painter.drawRect(rect)
            runs_on = shown.end is not None and shown.end > self._length() + 1e-6 and rect.width() > 14
            if runs_on:
                tip, middle = rect.right() - 2, rect.center().y()
                painter.setPen(QPen(text, 1.5))
                painter.drawPolyline(QPolygonF([QPointF(tip - 4, middle - 4), QPointF(tip, middle),
                                                QPointF(tip - 4, middle + 4)]))
            if rect.width() > 26:
                painter.setPen(text)
                inner = rect.adjusted(3, 0, -10 if runs_on else -2, 0)
                elided = painter.fontMetrics().elidedText(bar.label, Qt.TextElideMode.ElideRight,
                                                          max(0, int(inner.width())))
                if elided:
                    painter.drawText(inner, Qt.AlignVCenter | Qt.AlignLeft, elided)

        if start_s <= self._playhead <= end_s:
            x = self.x_of(self._playhead)
            painter.setPen(QPen(palette.color(QPalette.Highlight), 2))
            painter.drawLine(QPointF(x, 12), QPointF(x, area.bottom()))

    # ── mouse & wheel ───────────────────────────────────────────────

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt override
        if event.button() != Qt.LeftButton:
            return
        point = event.position()
        group_key = self._group_at(point)
        if group_key is not None:
            self.toggle_group(group_key)
            return
        bar, part = self.hit(point)
        if bar is None:
            if self._area().contains(point) or point.y() < self._area().top():
                self.seek_requested.emit(self.seconds_at(point.x()))
            return
        self.select(bar)
        if part in ("begin", "end") or (part == "body" and bar.begin_field):
            self._drag = (bar, part, point.x(), bar.begin)
            self._drag_preview = bar
            self._drag_moved = False

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt override
        point = event.position()
        if self._drag is None:
            bar, part = self.hit(point)
            if part in ("begin", "end"):
                self.setCursor(Qt.SizeHorCursor)
            elif part == "body" and bar is not None and bar.begin_field:
                self.setCursor(Qt.OpenHandCursor)
            else:
                self.setCursor(Qt.ArrowCursor)
            if bar is not None:
                if self._time_unit == "frames":
                    end = "instant" if bar.end is None else f"{int(round(bar.end * FPS))}f ({bar.end:.3f}s)"
                    begin_str = f"{int(round(bar.begin * FPS))}f ({bar.begin:.3f}s)"
                else:
                    end = "instant" if bar.end is None else f"{bar.end:.3f}s ({int(round(bar.end * FPS))}f)"
                    begin_str = f"{bar.begin:.3f}s ({int(round(bar.begin * FPS))}f)"
                QToolTip.showText(event.globalPosition().toPoint(),
                                  f"{bar.kind_name or bar.source}: {bar.label}\n{begin_str} → {end}", self)
            return
        bar, part, press_x, orig_begin = self._drag
        if part in ("begin", "end"):
            if not self._drag_moved and abs(point.x() - press_x) < _SLIDE_THRESHOLD_PX:
                return
            self._drag_moved = True
            try:
                self._drag_preview = with_edit(bar, retime_edit(bar, part, self.seconds_at(point.x())))
            except ValueError:
                pass  # past the other edge: keep the last valid position
        elif part == "body":
            if not self._drag_moved and abs(point.x() - press_x) < _SLIDE_THRESHOLD_PX:
                return
            self._drag_moved = True
            self.setCursor(Qt.ClosedHandCursor)
            delta_s = self.seconds_at(point.x()) - self.seconds_at(press_x)
            try:
                self._drag_preview = with_edit(bar, slide_edits(bar, orig_begin + delta_s))
            except ValueError:
                pass
        self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt override
        if self._drag is None:
            return
        bar, part, _press_x, _orig_begin = self._drag
        moved = self._drag_moved
        preview, self._drag, self._drag_preview, self._drag_moved = self._drag_preview, None, None, False
        self.setCursor(Qt.ArrowCursor)
        if not moved or preview is None or preview == bar:
            self.update()
            return
        if part in ("begin", "end"):
            seconds = preview.begin if part == "begin" else preview.end
            self.bar_retimed.emit(bar, retime_edit(bar, part, seconds))
        elif part == "body":
            self.bar_slid.emit(bar, slide_edits(bar, preview.begin))
        self.update()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt override
        bar, _part = self.hit(event.position())
        if bar is not None and bar.is_sound:
            self.audition_requested.emit(bar)

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802 - Qt override
        mods = event.modifiers()
        delta = event.angleDelta().y() or event.angleDelta().x()
        if not delta:
            super().wheelEvent(event)
            return
        if mods & Qt.ControlModifier:
            factor = 1.25 if delta > 0 else 0.8
            anchor = self.seconds_at(event.position().x())
            self.set_zoom(self._zoom * factor, anchor_seconds=anchor)
            event.accept()
            return
        if (mods & Qt.ShiftModifier or event.angleDelta().x()) and self._zoom > 1.0:
            step = self.visible_span() * 0.15 * (-1.0 if delta > 0 else 1.0)
            self.set_scroll_seconds(self._scroll_seconds + step)
            event.accept()
            return
        super().wheelEvent(event)


__all__ = ["CombatTimeline", "FPS"]
