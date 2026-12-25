"""The texture tools' icons: line drawings on a 24 unit grid, in the active theme's colours.

Each icon shows the thing the tool is named after or what it does to the texture. The
outline takes the button's text colour and the filled part the theme's accent, which
gives way to the text colour while the tool is chosen, on the accent background.
"""

from __future__ import annotations

from collections.abc import Callable
from math import cos, pi, sin

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFontMetrics, QIcon, QLinearGradient, QPainter, QPainterPath, QPalette, QPen
from PySide6.QtWidgets import QApplication

from cdmw.ui.shell.compact.icons import LineIconEngine

GRID = 24.0


class _Artist:
    """Draws one icon: ``line`` for outlines, ``fill`` for the part that carries the accent."""

    def __init__(self, painter: QPainter, line: QColor, fill: QColor) -> None:
        self.painter = painter
        self.line_colour = line
        self.fill_colour = fill

    def pen(self, width: float = 1.8, *, dashes: tuple[float, ...] = ()) -> QPen:
        pen = QPen(self.line_colour, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        if dashes:
            pen.setCapStyle(Qt.FlatCap)
            pen.setDashPattern([length / width for length in dashes])
        return pen

    def stroke(self, *points: tuple[float, float], width: float = 1.8, closed: bool = False,
               filled: bool = False) -> None:
        path = QPainterPath(QPointF(*points[0]))
        for point in points[1:]:
            path.lineTo(*point)
        if closed:
            path.closeSubpath()
        self.path(path, width=width, filled=filled)

    def path(self, path: QPainterPath, *, width: float = 1.8, filled: bool = False) -> None:
        self.painter.setPen(self.pen(width))
        self.painter.setBrush(self.fill_colour if filled else Qt.NoBrush)
        self.painter.drawPath(path)

    def area(self, path: QPainterPath) -> None:
        self.painter.fillPath(path, self.fill_colour)

    def dot(self, x: float, y: float, radius: float, colour: QColor | None = None) -> None:
        self.painter.setPen(Qt.NoPen)
        self.painter.setBrush(colour or self.line_colour)
        self.painter.drawEllipse(QPointF(x, y), radius, radius)


def _polygon(*points: tuple[float, float]) -> QPainterPath:
    path = QPainterPath(QPointF(*points[0]))
    for point in points[1:]:
        path.lineTo(*point)
    path.closeSubpath()
    return path


def _drop(x: float, top: float, bottom: float, half_width: float) -> QPainterPath:
    """A water drop with its tip at (x, top)."""

    round_y = bottom - half_width
    path = QPainterPath(QPointF(x, top))
    path.cubicTo(x + half_width * 0.35, top + (round_y - top) * 0.45, x + half_width, round_y - half_width * 0.75,
                 x + half_width, round_y)
    path.cubicTo(x + half_width, round_y + half_width * 0.56, x + half_width * 0.56, bottom, x, bottom)
    path.cubicTo(x - half_width * 0.56, bottom, x - half_width, round_y + half_width * 0.56, x - half_width, round_y)
    path.cubicTo(x - half_width, round_y - half_width * 0.75, x - half_width * 0.35, top + (round_y - top) * 0.45,
                 x, top)
    return path


def _paint(a: _Artist) -> None:
    # A brush: a long handle, and a wet tip that ends in a point.
    tip = QPainterPath(QPointF(8.2, 12.6))
    tip.cubicTo(5.0, 12.8, 5.2, 16.0, 4.6, 17.6)
    tip.cubicTo(4.2, 18.8, 3.4, 19.6, 2.6, 20.2)
    tip.cubicTo(5.6, 21.6, 11.6, 21.0, 11.6, 16.0)
    tip.closeSubpath()
    a.path(tip, filled=True)
    a.path(_polygon((9.0, 12.0), (18.4, 2.9), (21.3, 5.8), (12.2, 15.2)))


def _erase(a: _Artist) -> None:
    # An eraser standing on its worn end, on the line it rubs out.
    a.area(_polygon((3.6, 14.6), (8.3, 9.9), (14.5, 16.1), (10.4, 20.2), (8.2, 20.2)))
    a.stroke((8.2, 20.2), (3.6, 15.6), (3.6, 14.4), (14.2, 3.8), (15.4, 3.8), (20.6, 9.0), (20.6, 10.2), (10.6, 20.2),
             closed=True)
    a.stroke((8.3, 9.7), (14.7, 16.1))
    a.stroke((13.0, 20.2), (21.0, 20.2))


def _fill(a: _Artist) -> None:
    # A tipped paint bucket and the drop that falls from it.
    a.area(_polygon((3.4, 12.6), (17.8, 12.6), (10.6, 19.6)))
    a.stroke((10.4, 4.4), (18.4, 12.4), (10.6, 20.0), (2.8, 12.2), closed=True)
    a.stroke((6.4, 2.6), (11.8, 8.0))
    a.path(_drop(21.0, 14.0, 20.6, 1.7), width=1.4, filled=True)


def _gradient(a: _Artist) -> None:
    box = QRectF(3.4, 5.0, 17.2, 14.0)
    blend = QLinearGradient(box.topLeft(), box.topRight())
    clear = QColor(a.line_colour)
    clear.setAlpha(0)
    blend.setColorAt(0.0, a.line_colour)
    blend.setColorAt(1.0, clear)
    a.painter.setPen(a.pen())
    a.painter.setBrush(blend)
    a.painter.drawRoundedRect(box, 1.6, 1.6)


def _sharpen(a: _Artist) -> None:
    # A narrow cone with one lit side: an edge brought to a point.
    a.area(_polygon((12.0, 3.0), (19.4, 20.4), (12.0, 20.4)))
    a.stroke((12.0, 2.8), (19.6, 20.4), (4.4, 20.4), closed=True)
    a.stroke((12.0, 3.4), (12.0, 20.0), width=1.4)


def _soften(a: _Artist) -> None:
    drop = _drop(12.0, 2.8, 21.2, 6.6)
    a.path(drop, filled=True)
    shine = QPainterPath(QPointF(8.6, 15.0))
    shine.cubicTo(8.7, 16.9, 10.0, 18.1, 11.8, 18.2)
    a.path(shine, width=1.5)


def _smudge(a: _Artist) -> None:
    # A pointing finger, and the paint it drags along.
    hand = QPainterPath(QPointF(9.2, 14.6))
    hand.lineTo(9.2, 4.6)
    hand.cubicTo(9.2, 2.2, 12.8, 2.2, 12.8, 4.6)
    hand.lineTo(12.8, 9.4)
    hand.lineTo(18.2, 10.6)
    hand.cubicTo(20.0, 11.0, 20.8, 12.2, 20.5, 13.8)
    hand.lineTo(19.4, 18.4)
    hand.lineTo(11.4, 18.4)
    hand.lineTo(6.4, 13.6)
    hand.cubicTo(5.2, 12.2, 6.8, 10.6, 8.2, 11.6)
    hand.lineTo(9.2, 12.4)
    a.path(hand)
    smear = QPainterPath(QPointF(3.4, 21.4))
    smear.cubicTo(7.0, 19.8, 10.0, 22.6, 13.6, 21.4)
    smear.cubicTo(16.2, 20.6, 18.4, 21.0, 20.6, 21.6)
    pen = a.pen(2.2)
    pen.setColor(a.fill_colour)
    a.painter.setPen(pen)
    a.painter.drawPath(smear)


def _dodge_burn(a: _Artist) -> None:
    # Half sun, half dark.
    centre, radius = 12.0, 4.6
    dark = QPainterPath(QPointF(centre, centre - radius))
    dark.arcTo(QRectF(centre - radius, centre - radius, 2 * radius, 2 * radius), 90, -180)
    dark.closeSubpath()
    a.painter.fillPath(dark, a.line_colour)
    circle = QPainterPath()
    circle.addEllipse(QPointF(centre, centre), radius, radius)
    a.path(circle)
    pen = a.pen(1.9)
    pen.setColor(a.fill_colour)
    a.painter.setPen(pen)
    for step in range(3, 6):  # rays on the light side only
        angle = step * pi / 4
        for sign in ((1,) if step == 4 else (1, -1)):
            x, y = cos(angle), sin(angle) * sign
            a.painter.drawLine(QPointF(centre + x * 7.4, centre + y * 7.4), QPointF(centre + x * 10.0, centre + y * 10.0))
    a.stroke((12.0, 2.0), (12.0, 4.4))
    a.stroke((12.0, 19.6), (12.0, 22.0))


def _clone(a: _Artist) -> None:
    # A rubber stamp above the line it prints.
    stamp = QPainterPath(QPointF(9.8, 12.4))
    stamp.cubicTo(10.4, 9.8, 8.0, 8.4, 8.0, 6.2)
    stamp.cubicTo(8.0, 1.4, 16.0, 1.4, 16.0, 6.2)
    stamp.cubicTo(16.0, 8.4, 13.6, 9.8, 14.2, 12.4)
    stamp.lineTo(18.0, 12.4)
    stamp.cubicTo(19.4, 12.4, 20.4, 13.4, 20.4, 14.8)
    stamp.lineTo(20.4, 17.4)
    stamp.lineTo(3.6, 17.4)
    stamp.lineTo(3.6, 14.8)
    stamp.cubicTo(3.6, 13.4, 4.6, 12.4, 6.0, 12.4)
    stamp.closeSubpath()
    a.path(stamp)
    pen = a.pen(2.2)
    pen.setColor(a.fill_colour)
    a.painter.setPen(pen)
    a.painter.drawLine(QPointF(4.4, 21.2), QPointF(19.6, 21.2))


def _heal(a: _Artist) -> None:
    # A plaster.
    a.painter.save()
    a.painter.translate(12.0, 12.0)
    a.painter.rotate(-45)
    pad = QPainterPath()
    pad.addRect(QRectF(-4.2, -4.4, 8.4, 8.8))
    a.area(pad)
    strip = QPainterPath()
    strip.addRoundedRect(QRectF(-10.6, -4.6, 21.2, 9.2), 4.6, 4.6)
    a.path(strip)
    a.stroke((-4.2, -4.4), (-4.2, 4.4), width=1.5)
    a.stroke((4.2, -4.4), (4.2, 4.4), width=1.5)
    for x, y in ((-1.4, -1.4), (1.4, -1.4), (-1.4, 1.4), (1.4, 1.4)):
        a.dot(x, y, 0.75)
    a.painter.restore()


def _patch(a: _Artist) -> None:
    # The spot to repair, and the piece laid over it.
    a.painter.setPen(a.pen(1.6, dashes=(2.4, 2.0)))
    a.painter.setBrush(Qt.NoBrush)
    a.painter.drawPolyline([QPointF(8.0, 14.6), QPointF(3.4, 14.6), QPointF(3.4, 3.4), QPointF(14.6, 3.4),
                            QPointF(14.6, 8.0)])
    cloth = QPainterPath()
    cloth.addRoundedRect(QRectF(8.6, 8.6, 12.4, 12.4), 1.2, 1.2)
    a.path(cloth, filled=True)
    a.stroke((12.4, 14.8), (17.2, 14.8), width=1.6)
    a.stroke((14.8, 12.4), (14.8, 17.2), width=1.6)


def _move(a: _Artist) -> None:
    a.stroke((12.0, 3.0), (12.0, 21.0))
    a.stroke((3.0, 12.0), (21.0, 12.0))
    a.stroke((9.0, 5.8), (12.0, 2.8), (15.0, 5.8))
    a.stroke((9.0, 18.2), (12.0, 21.2), (15.0, 18.2))
    a.stroke((5.8, 9.0), (2.8, 12.0), (5.8, 15.0))
    a.stroke((18.2, 9.0), (21.2, 12.0), (18.2, 15.0))


def _select_rect(a: _Artist) -> None:
    box = QRectF(3.6, 5.4, 16.8, 13.2)
    path = QPainterPath()
    path.addRect(box)
    area = QColor(a.fill_colour)
    area.setAlphaF(area.alphaF() * 0.35)
    a.painter.fillPath(path, area)
    a.painter.setPen(a.pen(1.9, dashes=(3.1, 2.3)))
    a.painter.setBrush(Qt.NoBrush)
    a.painter.drawPath(path)


def _lasso(a: _Artist) -> None:
    # A loop of rope, its knot and the end that hangs from it.
    a.path(_ellipse(12.4, 8.8, 9.2, 6.2))
    a.path(_ellipse(6.6, 15.0, 2.0, 1.8), filled=True)
    rope = QPainterPath(QPointF(6.8, 16.8))
    rope.cubicTo(7.0, 19.4, 9.0, 21.2, 12.4, 21.4)
    a.path(rope)


def _ellipse(x: float, y: float, rx: float, ry: float) -> QPainterPath:
    path = QPainterPath()
    path.addEllipse(QPointF(x, y), rx, ry)
    return path


def _recolor(a: _Artist) -> None:
    # A painter's palette with a brush mark ready to swap colours.
    palette = QPainterPath(QPointF(12.0, 2.8))
    palette.cubicTo(6.4, 2.8, 2.6, 7.0, 2.6, 12.0)
    palette.cubicTo(2.6, 17.2, 6.8, 21.2, 11.4, 21.2)
    palette.cubicTo(13.6, 21.2, 14.2, 19.8, 13.6, 18.2)
    palette.cubicTo(12.8, 16.0, 14.0, 14.4, 16.2, 14.4)
    palette.lineTo(18.4, 14.4)
    palette.cubicTo(20.4, 14.4, 21.4, 13.0, 21.4, 11.2)
    palette.cubicTo(21.4, 6.2, 17.4, 2.8, 12.0, 2.8)
    a.path(palette)
    a.dot(7.0, 12.8, 1.6)
    a.dot(9.2, 7.6, 1.6, a.fill_colour)
    a.dot(14.8, 7.2, 1.6)


_DRAWINGS: dict[str, Callable[[_Artist], None]] = {
    "paint": _paint,
    "erase": _erase,
    "fill": _fill,
    "gradient": _gradient,
    "recolor": _recolor,
    "sharpen": _sharpen,
    "soften": _soften,
    "smudge": _smudge,
    "dodge_burn": _dodge_burn,
    "clone": _clone,
    "heal": _heal,
    "patch": _patch,
    "select_rect": _select_rect,
    "lasso": _lasso,
    "move": _move,
}


class _ToolIconEngine(LineIconEngine):
    def clone(self):
        return _ToolIconEngine(self.name, self.palette, self.extent)

    def state_key(self, mode, state) -> tuple:
        return ("texture-tool", mode, state)

    def draw(self, painter, extent: float, mode, state) -> None:
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.scale(extent / GRID, extent / GRID)
        line = self.palette.color(QPalette.ColorRole.ButtonText)
        fill = QColor(line if state == QIcon.State.On else self.palette.color(QPalette.ColorRole.Highlight))
        if state == QIcon.State.On:
            fill.setAlphaF(0.55)
        if mode == QIcon.Mode.Disabled:
            painter.setOpacity(0.4)
        _DRAWINGS[self.name](_Artist(painter, line, fill))


def texture_tool_icon(tool_key: str, palette: QPalette | None = None) -> QIcon:
    if tool_key not in _DRAWINGS:
        return QIcon()
    if palette is None:
        palette = QApplication.palette()
    return QIcon(_ToolIconEngine(tool_key, palette, 64))


def texture_tool_icon_size(metrics: QFontMetrics) -> int:
    """A little taller than the tool's name beside it, at any text size."""

    return max(18, min(28, metrics.height() + 5))


__all__ = ["texture_tool_icon", "texture_tool_icon_size"]
