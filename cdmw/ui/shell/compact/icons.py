"""Small palette-aware vector icons for the compact shell."""

from __future__ import annotations

from math import ceil

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QIconEngine, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer


# Official Clyde symbol, unmodified geometry; use Discord's black/white variants.
# https://discord.com/branding
# https://cdn.prod.website-files.com/6257adef93867e50d84d30e2/66e3d7f4ef6498ac018f2c55_Symbol.svg
_DISCORD_SYMBOL = b'''<svg viewBox="0 0 64 48" xmlns="http://www.w3.org/2000/svg">
<path d="M40.575 0C39.9562 1.09866 39.4006 2.2352 38.8954 3.397C34.0967 2.67719 29.2096 2.67719 24.3982 3.397C23.9057 2.2352 23.3374 1.09866 22.7186 0C18.2104 0.770324 13.8157 2.12155 9.64839 4.02841C1.38951 16.2652 -0.845688 28.1863 0.265599 39.9432C5.10222 43.517 10.5197 46.2447 16.2909 47.9874C17.5916 46.2447 18.7407 44.3883 19.7257 42.4562C17.8568 41.7616 16.0509 40.8903 14.3208 39.88C14.7755 39.5517 15.2175 39.2107 15.6468 38.8824C25.7873 43.6559 37.5316 43.6559 47.6847 38.8824C48.1141 39.236 48.5561 39.577 49.0107 39.88C47.2806 40.9029 45.4748 41.7616 43.5931 42.4688C44.5781 44.4009 45.7273 46.2573 47.028 48C52.7991 46.2573 58.2167 43.5422 63.0533 39.9684C64.3666 26.3299 60.8055 14.5099 53.6452 4.04104C49.4905 2.13418 45.0959 0.782952 40.5876 0.0252565L40.575 0ZM21.1401 32.7072C18.0209 32.7072 15.4321 29.8785 15.4321 26.3804C15.4321 22.8824 17.9199 20.041 21.1275 20.041C24.3351 20.041 26.886 22.895 26.8354 26.3804C26.7849 29.8658 24.3224 32.7072 21.1401 32.7072ZM42.1788 32.7072C39.047 32.7072 36.4834 29.8785 36.4834 26.3804C36.4834 22.8824 38.9712 20.041 42.1788 20.041C45.3864 20.041 47.9246 22.895 47.8741 26.3804C47.8236 29.8658 45.3611 32.7072 42.1788 32.7072Z" fill="white"/>
</svg>'''


#: The one icon that is not in the theme's colours: a heart is red.
_HEART = QColor("#e05263")

_PIXMAP_CACHE: dict[tuple, QPixmap] = {}
_PIXMAP_CACHE_MAX = 512
_DISCORD_RENDERERS: dict[bytes, QSvgRenderer] = {}


def _line(painter: QPainter, *points: tuple[float, float]) -> None:
    for start, end in zip(points, points[1:]):
        painter.drawLine(QPointF(*start), QPointF(*end))


class LineIconEngine(QIconEngine):
    def __init__(self, name: str, palette: QPalette, extent: int) -> None:
        super().__init__()
        self.name = name
        self.palette = QPalette(palette)
        self.extent = max(12, int(extent))
        self._color_key = (
            palette.color(QPalette.ColorRole.ButtonText).rgba(),
            palette.color(QPalette.ColorRole.Highlight).rgba(),
            palette.color(QPalette.ColorRole.Window).rgba(),
        )

    def clone(self):
        return LineIconEngine(self.name, self.palette, self.extent)

    def paint(self, painter, rect, mode, state):
        painter.save()
        extent = min(rect.width(), rect.height(), self.extent)
        # At the left of its room: a size wider than the icon leaves clear space before the text.
        painter.translate(rect.x(), rect.y() + (rect.height() - extent) / 2)
        self.draw(painter, extent, mode, state)
        painter.restore()

    def draw(self, painter, extent: float, mode, state) -> None:
        _paint_icon(painter, self.name, self.palette, extent)

    def state_key(self, mode, state) -> tuple:
        """What of the button's state the drawing depends on; these icons look the same in all."""

        return ()

    def pixmap(self, size, mode, state):
        return self.scaledPixmap(size, mode, state, 1.0)

    def scaledPixmap(self, size, mode, state, scale):
        key = (
            self.name,
            self.extent,
            self._color_key,
            self.state_key(mode, state),
            size.width(),
            size.height(),
            round(float(scale), 3),
        )
        cached = _PIXMAP_CACHE.get(key)
        if cached is not None:
            return cached
        pixmap = QPixmap(QSize(max(1, ceil(size.width() * scale)), max(1, ceil(size.height() * scale))))
        pixmap.setDevicePixelRatio(scale)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        try:
            self.paint(painter, QRect(0, 0, size.width(), size.height()), mode, state)
        finally:
            painter.end()
        if len(_PIXMAP_CACHE) >= _PIXMAP_CACHE_MAX:
            _PIXMAP_CACHE.clear()
        _PIXMAP_CACHE[key] = pixmap
        return pixmap


def compact_line_icon(name: str, palette: QPalette, *, size: int = 18) -> QIcon:
    """Rasterize vector artwork at the requesting window's device pixel ratio."""
    return QIcon(LineIconEngine(name, palette, size))


def _paint_icon(painter: QPainter, name: str, palette: QPalette, extent: int) -> None:
    painter.setRenderHint(QPainter.Antialiasing, True)
    color = palette.color(QPalette.ColorRole.ButtonText)
    accent = palette.color(QPalette.ColorRole.Highlight)
    pen = QPen(color, 18.0 / 13.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    scale = extent / 18.0
    painter.scale(scale, scale)
    key = str(name or "").lower()

    if key == "folder":
        path = QPainterPath(QPointF(2.0, 5.0))
        path.lineTo(7.0, 5.0)
        path.lineTo(8.5, 7.0)
        path.lineTo(16.0, 7.0)
        path.lineTo(15.0, 15.0)
        path.lineTo(2.0, 15.0)
        path.closeSubpath()
        painter.drawPath(path)
    elif key in {"model", "mesh"}:
        _line(painter, (9, 2), (15, 5.5), (15, 12.5), (9, 16), (3, 12.5), (3, 5.5), (9, 2))
        _line(painter, (3, 5.5), (9, 9), (15, 5.5))
        _line(painter, (9, 9), (9, 16))
    elif key == "image":
        painter.drawRect(QRectF(2.5, 3.0, 13.0, 12.0))
        painter.drawEllipse(QPointF(12.5, 6.0), 1.2, 1.2)
        _line(painter, (4, 13), (7.5, 9.5), (10, 12), (12, 10), (15, 13))
    elif key == "add":
        painter.drawRect(QRectF(2.5, 2.5, 13.0, 13.0))
        _line(painter, (9, 5.5), (9, 12.5))
        _line(painter, (5.5, 9), (12.5, 9))
    elif key == "person":
        painter.drawEllipse(QPointF(9, 4), 2, 2)
        _line(painter, (9, 6), (9, 12), (5, 16))
        _line(painter, (9, 12), (13, 16))
        _line(painter, (4, 8), (9, 9), (14, 8))
    elif key == "speed":
        # A gauge: a half dial with its needle leaning fast.
        painter.drawArc(QRectF(2.5, 4.0, 13.0, 13.0), 0, 180 * 16)
        _line(painter, (9, 10.5), (13, 6.5))
        painter.drawEllipse(QPointF(9, 10.5), 1.0, 1.0)
        _line(painter, (2.5, 13.5), (15.5, 13.5))
    elif key == "sword":
        _line(painter, (15, 3), (7, 11))
        _line(painter, (15, 3), (15, 5.5), (8.5, 12.5))
        _line(painter, (4.5, 9), (9, 13.5))
        _line(painter, (6.5, 11.5), (3, 15))
    elif key == "motion":
        # A motion curve through its keys.
        path = QPainterPath(QPointF(3, 13.5))
        path.cubicTo(6, 13.5, 6, 5, 9, 5)
        path.cubicTo(12, 5, 12, 11, 15, 11)
        painter.drawPath(path)
        painter.setBrush(color)
        for x, y in ((3, 13.5), (9, 5), (15, 11)):
            painter.drawEllipse(QPointF(x, y), 1.3, 1.3)
    elif key == "timeline":
        # Bars on a timeline, with the playhead.
        painter.drawRect(QRectF(2.5, 3.5, 7.0, 2.6))
        painter.drawRect(QRectF(6.0, 8.0, 9.0, 2.6))
        painter.drawRect(QRectF(2.5, 12.5, 5.0, 2.6))
        _line(painter, (11.5, 2), (11.5, 16))
    elif key == "audio":
        # A speaker with two sound waves.
        _line(painter, (2.5, 7), (5.5, 7), (9.5, 3.5), (9.5, 14.5), (5.5, 11), (2.5, 11), (2.5, 7))
        painter.drawArc(QRectF(7.0, 6.0, 6.0, 6.0), -60 * 16, 120 * 16)
        painter.drawArc(QRectF(6.0, 3.5, 11.0, 11.0), -60 * 16, 120 * 16)
    elif key == "layers":
        _line(painter, (2.5, 6), (9, 2.5), (15.5, 6), (9, 9.5), (2.5, 6))
        _line(painter, (3, 9), (9, 12.5), (15, 9))
        _line(painter, (3, 12), (9, 15.5), (15, 12))
    elif key == "swap":
        _line(painter, (3, 6), (14, 6), (11.5, 3.5))
        _line(painter, (15, 12), (4, 12), (6.5, 14.5))
    elif key == "droplet":
        path = QPainterPath(QPointF(9, 2))
        path.cubicTo(7.5, 5.0, 4.0, 8.5, 4.0, 11.0)
        path.cubicTo(4.0, 14.0, 6.2, 16.0, 9.0, 16.0)
        path.cubicTo(11.8, 16.0, 14.0, 14.0, 14.0, 11.0)
        path.cubicTo(14.0, 8.5, 10.5, 5.0, 9.0, 2.0)
        painter.drawPath(path)
    elif key == "brush":
        _line(painter, (3, 15), (6, 12), (13.5, 4.5), (15.5, 2.5))
        _line(painter, (5.5, 11.5), (9, 15), (3, 16), (3, 15))
    elif key == "package":
        painter.drawRoundedRect(QRectF(2.5, 4.5, 13.0, 11.0), 1.0, 1.0)
        _line(painter, (2.5, 8), (15.5, 8))
        _line(painter, (7, 5), (7, 8), (11, 8), (11, 5))
    elif key == "table":
        # A sheet of rows and columns.
        painter.drawRect(QRectF(2.5, 3.0, 13.0, 12.0))
        _line(painter, (2.5, 7.0), (15.5, 7.0))
        _line(painter, (2.5, 11.0), (15.5, 11.0))
        _line(painter, (7.0, 3.0), (7.0, 15.0))
    elif key == "document":
        path = QPainterPath(QPointF(4, 2))
        path.lineTo(11, 2)
        path.lineTo(15, 6)
        path.lineTo(15, 16)
        path.lineTo(4, 16)
        path.closeSubpath()
        painter.drawPath(path)
        _line(painter, (11, 2), (11, 6), (15, 6))
        _line(painter, (6.5, 9), (12.5, 9))
        _line(painter, (6.5, 12), (12.5, 12))
    elif key == "globe":
        painter.drawEllipse(QRectF(2.5, 2.5, 13.0, 13.0))
        painter.drawEllipse(QRectF(6.0, 2.5, 6.0, 13.0))
        _line(painter, (3, 7), (15, 7))
        _line(painter, (3, 11), (15, 11))
    elif key == "discord":
        background = palette.color(QPalette.ColorRole.Window)
        channels = (background.redF(), background.greenF(), background.blueF())
        linear = (value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4 for value in channels)
        luminance = sum(weight * value for weight, value in zip((0.2126, 0.7152, 0.0722), linear))
        ink = b"black" if luminance > 0.179 else b"white"
        renderer = _DISCORD_RENDERERS.get(ink)
        if renderer is None:
            renderer = QSvgRenderer(_DISCORD_SYMBOL.replace(b'fill="white"', b'fill="' + ink + b'"'))
            _DISCORD_RENDERERS[ink] = renderer
        renderer.render(painter, QRectF(1, 3, 16, 12))
    elif key == "book":
        path = QPainterPath(QPointF(2.5, 4))
        path.quadTo(6, 3, 9, 6)
        path.quadTo(12, 3, 15.5, 4)
        path.lineTo(15.5, 15)
        path.quadTo(12, 14, 9, 16)
        path.quadTo(6, 14, 2.5, 15)
        path.closeSubpath()
        painter.drawPath(path)
        _line(painter, (9, 6), (9, 16))
    elif key == "search":
        painter.drawEllipse(QRectF(2.5, 2.5, 9.5, 9.5))
        _line(painter, (11, 11), (16, 16))
    elif key == "bug":
        head = QPainterPath(QPointF(6.5, 6))
        head.cubicTo(6.5, 2.5, 11.5, 2.5, 11.5, 6)
        painter.drawPath(head)
        painter.drawRoundedRect(QRectF(5, 6, 8, 10), 2.5, 2.5)
        _line(painter, (7.2, 3.9), (5.5, 2))
        _line(painter, (10.8, 3.9), (12.5, 2))
        _line(painter, (9, 8), (9, 15.5))
        _line(painter, (5, 8), (3.5, 6.5), (2, 6.5))
        _line(painter, (13, 8), (14.5, 6.5), (16, 6.5))
        _line(painter, (5, 11), (2, 11))
        _line(painter, (13, 11), (16, 11))
        _line(painter, (5.5, 14), (3.5, 15.5), (2, 15.5))
        _line(painter, (12.5, 14), (14.5, 15.5), (16, 15.5))
    elif key in {"chevron_down", "chevron_up"}:
        points = ((4, 6), (9, 11), (14, 6)) if key.endswith("down") else ((4, 12), (9, 7), (14, 12))
        _line(painter, *points)
    elif key == "activity":
        pen.setColor(accent)
        painter.setPen(pen)
        _line(painter, (2, 10), (5.5, 10), (7.5, 5), (10, 14), (12, 8), (16, 8))
    elif key == "settings":
        _line(painter, (2.5, 4.5), (5.0, 4.5))
        _line(painter, (9.0, 4.5), (15.5, 4.5))
        painter.drawEllipse(QRectF(5.0, 2.5, 4.0, 4.0))
        _line(painter, (2.5, 9.0), (9.5, 9.0))
        _line(painter, (13.5, 9.0), (15.5, 9.0))
        painter.drawEllipse(QRectF(9.5, 7.0, 4.0, 4.0))
        _line(painter, (2.5, 13.5), (6.5, 13.5))
        _line(painter, (10.5, 13.5), (15.5, 13.5))
        painter.drawEllipse(QRectF(6.5, 11.5, 4.0, 4.0))
    elif key == "more":
        for x in (5.0, 9.0, 13.0):
            painter.drawEllipse(QPointF(x, 9), 0.9, 0.9)
    elif key == "alert":
        path = QPainterPath(QPointF(9.0, 2.5))
        path.lineTo(15.5, 14.5)
        path.lineTo(2.5, 14.5)
        path.closeSubpath()
        painter.drawPath(path)
        _line(painter, (9.0, 6.8), (9.0, 10.6))
        painter.drawEllipse(QPointF(9.0, 12.6), 0.65, 0.65)
    elif key == "heart":
        painter.setPen(Qt.NoPen)
        painter.setBrush(_HEART)
        path = QPainterPath(QPointF(9.0, 15.0))
        path.cubicTo(2.8, 10.2, 2.0, 7.2, 3.4, 4.8)
        path.cubicTo(4.6, 2.8, 7.2, 2.6, 9.0, 4.7)
        path.cubicTo(10.8, 2.6, 13.4, 2.8, 14.6, 4.8)
        path.cubicTo(16.0, 7.2, 15.2, 10.2, 9.0, 15.0)
        painter.drawPath(path)
    elif key == "plus":
        _line(painter, (9, 3.5), (9, 14.5))
        _line(painter, (3.5, 9), (14.5, 9))
    elif key == "refresh":
        painter.drawArc(QRectF(3.0, 3.0, 12.0, 12.0), 50 * 16, 285 * 16)
        _line(painter, (13.6, 2.2), (13.4, 5.6), (10.0, 5.4))
    elif key in {"export", "import"}:
        # A tray, with an arrow out of it or into it.
        _line(painter, (3, 11), (3, 15), (15, 15), (15, 11))
        _line(painter, (9, 2.5), (9, 11))
        if key == "export":
            _line(painter, (5.8, 5.7), (9, 2.5), (12.2, 5.7))
        else:
            _line(painter, (5.8, 7.8), (9, 11), (12.2, 7.8))
    elif key == "save":
        _line(painter, (3, 3), (12.5, 3), (15, 5.5), (15, 15), (3, 15), (3, 3))
        _line(painter, (6, 3), (6, 6.5), (11, 6.5), (11, 3))
        _line(painter, (5.5, 15), (5.5, 10.5), (12.5, 10.5), (12.5, 15))
    elif key == "trash":
        _line(painter, (3, 4.8), (15, 4.8))
        _line(painter, (6.8, 4.6), (7.2, 2.6), (10.8, 2.6), (11.2, 4.6))
        _line(painter, (4.4, 5), (5.2, 15.4), (12.8, 15.4), (13.6, 5))
        _line(painter, (7.4, 7.8), (7.6, 12.6))
        _line(painter, (10.6, 7.8), (10.4, 12.6))
    elif key in {"undo", "redo"}:
        if key == "redo":
            painter.translate(18, 0)
            painter.scale(-1, 1)
        path = QPainterPath(QPointF(3, 6.5))
        path.lineTo(10.5, 6.5)
        path.cubicTo(16.5, 6.5, 16.5, 14.5, 10.5, 14.5)
        path.lineTo(6.5, 14.5)
        painter.drawPath(path)
        _line(painter, (6.4, 3), (3, 6.5), (6.4, 10))
    elif key == "play":
        painter.setBrush(color)
        painter.drawPolygon([QPointF(5.5, 3.5), QPointF(14, 9), QPointF(5.5, 14.5)])
    elif key == "pause":
        painter.setBrush(color)
        painter.drawRect(QRectF(5, 4, 2, 10))
        painter.drawRect(QRectF(11, 4, 2, 10))
    elif key == "stop":
        painter.setBrush(color)
        painter.drawRoundedRect(QRectF(4.5, 4.5, 9, 9), 0.8, 0.8)
    elif key == "copy":
        painter.drawRoundedRect(QRectF(6.5, 6.5, 9, 9), 1.2, 1.2)
        _line(painter, (4, 11.5), (2.5, 11.5), (2.5, 2.5), (11.5, 2.5), (11.5, 4))
    elif key == "filter":
        _line(painter, (2.5, 3.5), (15.5, 3.5), (10.7, 9.3), (10.7, 14.5), (7.3, 12.7), (7.3, 9.3), (2.5, 3.5))
    elif key == "edit":
        _line(painter, (3, 15), (3.8, 11.4), (12, 3.2), (14.8, 6), (6.6, 14.2), (3, 15))
        _line(painter, (10, 5.2), (12.8, 8))
    elif key == "up":
        _line(painter, (4.5, 7.5), (9, 3), (13.5, 7.5))
        _line(painter, (9, 3.4), (9, 15))
    elif key == "down":
        _line(painter, (4.5, 10.5), (9, 15), (13.5, 10.5))
        _line(painter, (9, 14.6), (9, 3))
    elif key == "back":
        _line(painter, (7.5, 4.5), (3, 9), (7.5, 13.5))
        _line(painter, (3.4, 9), (15, 9))
    elif key == "link":
        # An arrow out of a frame: the thing opens in another place.
        _line(painter, (8, 3.5), (3, 3.5), (3, 15), (14.5, 15), (14.5, 10))
        _line(painter, (11, 2.8), (15.2, 2.8), (15.2, 7))
        _line(painter, (15, 3), (8.5, 9.5))
    elif key.startswith("spinner_"):
        try:
            frame = int(key.split("_", 1)[1]) % 8
        except ValueError:
            frame = 0
        pen.setColor(accent)
        painter.setPen(pen)
        painter.drawArc(QRectF(3.0, 3.0, 12.0, 12.0), (-frame * 45) * 16, 270 * 16)
    else:
        painter.drawEllipse(QRectF(3.0, 3.0, 12.0, 12.0))

__all__ = ["compact_line_icon"]
