"""Draw a tattoo design from nothing: an SVG drawing, brush strokes, or both.

The canvas starts see-through. The SVG is drawn first and the strokes go over it in order;
a stroke can be thin at its ends like a pen or brush line, and can also take ink away.
Everything a design is made of ends up as ink strength in the picture's alpha, which is
what the game's tattoo sheets hold.
"""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ElementTree
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
MAX_CANVAS = 4096
MIN_CANVAS = 16
MAX_SVG_CHARS = 2_000_000
MAX_STROKES = 2000
MAX_STROKE_POINTS = 4000
_MAX_SAMPLES = 400_000
#: Elements the renderer leaves out. The rest of static SVG is drawn.
_NOT_DRAWN = frozenset(("textPath", "foreignObject", "script", "animate", "animateTransform", "animateMotion", "set",
                        "tref"))
_URL_RE = re.compile(r"url\(\s*['\"]?\s*(?!#)", re.IGNORECASE)
_SVG_ROOT_RE = re.compile(r"<(?:\w+:)?svg[\s>/]")
_SPACE_RE = re.compile(r"\s*")


class TattooDesignError(ValueError):
    """A drawing or picture that cannot become a design, with the reason to show."""


@dataclass(frozen=True, slots=True)
class Drawing:
    """RGBA pixels with straight alpha, and what the drawer should know about them."""

    pixels: np.ndarray
    notes: tuple[str, ...] = ()


def _local(tag: object) -> str:
    return str(tag).rsplit("}", 1)[-1]


def _svg_size(root: ElementTree.Element) -> tuple[float, float] | None:
    box = re.split(r"[\s,]+", (root.get("viewBox") or "").strip())
    try:
        if len(box) == 4 and float(box[2]) > 0 and float(box[3]) > 0:
            return float(box[2]), float(box[3])
        width, height = (float(re.sub(r"(px|pt|mm|cm|in)\s*\Z", "", (root.get(key) or "").strip()))
                         for key in ("width", "height"))
    except ValueError:
        return None
    return (width, height) if width > 0 and height > 0 else None


def _clips_as_masks(root: ElementTree.Element) -> None:
    """The renderer draws masks but no clip paths. A clip is a mask that is white inside."""

    def renamed(style: str) -> str:
        return re.sub(r"(^|;)\s*clip-path\s*:", r"\1mask:", style)

    clips = [node for node in root.iter() if _local(node.tag) == "clipPath"]
    if not clips:
        return
    for node in root.iter():
        if "clip-path" in node.attrib and "mask" not in node.attrib:
            node.set("mask", node.attrib.pop("clip-path"))
        if "clip-path" in (node.get("style") or ""):
            node.set("style", renamed(node.get("style") or ""))
    for clip in clips:
        clip.tag = f"{{{SVG_NS}}}mask"
        if clip.attrib.pop("clipPathUnits", "") == "objectBoundingBox":
            clip.set("maskContentUnits", "objectBoundingBox")
        for node in clip.iter():
            if node is clip:
                continue
            node.attrib.pop("style", None)
            node.set("fill", "#ffffff")
            node.set("stroke", "none")
            if node.get("clip-rule"):
                node.set("fill-rule", node.attrib.pop("clip-rule"))


def _after_comments(text: str) -> int:
    """Where the text goes on after the comments it opens with, found in one pass."""

    at = 0
    while text.startswith("<!--", at):
        end = text.find("-->", at + 4)
        if end < 0:
            break
        at = _SPACE_RE.match(text, end + 3).end()
    return at


def read_svg(text: str, width: int, height: int) -> tuple[bytes, tuple[float, float], tuple[str, ...]]:
    """A checked SVG ready to be drawn, its size, and notes on what will be missing.

    Elements without their ``<svg>`` root are drawn on a ``width`` by ``height`` canvas. A
    drawing that reaches for another file or declares entities is refused.
    """

    text = str(text or "").strip().lstrip("\ufeff")
    if not text:
        raise TattooDesignError("The SVG is empty.")
    if len(text) > MAX_SVG_CHARS:
        raise TattooDesignError("The SVG is too long.")
    if "<!ENTITY" in text.upper():
        raise TattooDesignError("This SVG declares entities, which CDMW does not read. Save it as a plain SVG first.")
    text = re.sub(r"<!DOCTYPE[^>\[]*(\[[^\]]*\]\s*)?>", "", text, count=1, flags=re.IGNORECASE)
    text = re.sub(r"\A\s*<\?xml.*?\?>", "", text, flags=re.DOTALL).strip()
    if not _SVG_ROOT_RE.match(text, _after_comments(text)):
        text = (f'<svg xmlns="{SVG_NS}" xmlns:xlink="{XLINK_NS}" viewBox="0 0 {width} {height}">{text}</svg>')
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as error:
        raise TattooDesignError(f"The SVG is not well formed: {error}.") from None
    if _local(root.tag) != "svg":
        raise TattooDesignError("The drawing must be an SVG.")
    missing: set[str] = set()
    for node in root.iter():
        name = _local(node.tag)
        if not str(node.tag).startswith("{") and isinstance(node.tag, str):
            node.tag = f"{{{SVG_NS}}}{node.tag}"
        if name in _NOT_DRAWN or (name == "svg" and node is not root):
            missing.add(name)
        for key, value in node.attrib.items():
            if _local(key) == "href" and not value.strip().startswith(("#", "data:")):
                raise TattooDesignError("The SVG uses another file. Put that picture into the SVG, or import it "
                                        "as its own design.")
            if _URL_RE.search(value):
                raise TattooDesignError("The SVG uses another file or web address, which CDMW does not open.")
        if name == "style" and node.text and (_URL_RE.search(node.text) or "@import" in node.text):
            raise TattooDesignError("The SVG uses another file or web address, which CDMW does not open.")
    _clips_as_masks(root)
    size = _svg_size(root) or (float(width), float(height))
    if not root.get("viewBox"):
        root.set("viewBox", f"0 0 {size[0]:g} {size[1]:g}")
    ElementTree.register_namespace("", SVG_NS)
    ElementTree.register_namespace("xlink", XLINK_NS)
    notes = [f"Not drawn, because CDMW's SVG drawing leaves it out: <{name}> elements." for name in sorted(missing)]
    return ElementTree.tostring(root), size, (*notes, *_font_notes(root))


def _font_notes(root: ElementTree.Element) -> list[str]:
    """Fonts the drawing asks for that this computer does not have."""

    from PySide6.QtGui import QFontDatabase, QGuiApplication

    if QGuiApplication.instance() is None or not any(_local(node.tag) == "text" for node in root.iter()):
        return []
    asked: list[str] = []
    for node in root.iter():
        styles = [f"font-family:{node.get('font-family')}" if node.get("font-family") else "", node.get("style") or ""]
        if _local(node.tag) == "style":
            styles.append(node.text or "")
        for found in re.findall(r"font-family\s*:\s*([^;}]+)", ";".join(styles)):
            asked.append(found)
    generic = {"serif", "sans-serif", "monospace", "cursive", "fantasy", "system-ui"}
    have = {family.casefold() for family in QFontDatabase.families()}
    notes = []
    for families in dict.fromkeys(asked):
        names = [name.strip().strip("'\"") for name in families.split(",") if name.strip()]
        if names and not any(name.casefold() in have for name in names):
            wanted = [name for name in names if name.casefold() not in generic]
            notes.append(f"No installed font is called {' or '.join(wanted)}; another one was used." if wanted else
                         f"The font {names[0]} is this computer's own choice; name an installed font to be sure of it.")
    return notes


def installed_fonts() -> list[str]:
    from PySide6.QtGui import QFontDatabase

    return [family for family in QFontDatabase.families() if not family.startswith("@")]


# ----- strokes ------------------------------------------------------------------------------------
def _numbers(value: object, what: str) -> np.ndarray:
    try:
        array = np.asarray(value, dtype=np.float64)
    except (TypeError, ValueError):
        raise TattooDesignError(f"{what} must be numbers.") from None
    if not np.isfinite(array).all():
        raise TattooDesignError(f"{what} must be numbers.")
    return array


def smooth_line(points: np.ndarray, closed: bool, spacing: float) -> tuple[np.ndarray, np.ndarray]:
    """A smooth line through every point, sampled about every ``spacing`` pixels, and where
    each sample lies among the points (0 at the first, 1 at the second, and so on)."""

    count = len(points)
    if count < 3:
        closed = False
    around = np.vstack([points[-1:], points, points[:2]]) if closed else np.vstack([points[:1], points, points[-1:]])
    lines, places = [], []
    for index in range(count if closed else count - 1):
        before, start, end, after = around[index:index + 4]
        # Centripetal Catmull-Rom: no loops or overshoot between uneven points.
        knots = np.cumsum([0.0, *(max(math.sqrt(math.dist(a, b)), 1e-4)
                                  for a, b in ((before, start), (start, end), (end, after)))])
        steps = max(1, min(2000, math.ceil(math.dist(start, end) / spacing)))
        t = knots[1] + (knots[2] - knots[1]) * np.arange(steps)[:, None] / steps

        def mix(a, b, low, high, at=t):
            return (a * (high - at) + b * (at - low)) / (high - low)

        first, second, third = (mix(before, start, knots[0], knots[1]), mix(start, end, knots[1], knots[2]),
                                mix(end, after, knots[2], knots[3]))
        lines.append(mix(mix(first, second, knots[0], knots[2]), mix(second, third, knots[1], knots[3]),
                         knots[1], knots[2]))
        places.append(index + np.arange(steps) / steps)
    lines.append(points[:1] if closed else points[-1:])
    places.append(np.array([float(count if closed else count - 1)]))
    return np.concatenate(lines), np.concatenate(places)


def straight_line(points: np.ndarray, spacing: float) -> tuple[np.ndarray, np.ndarray]:
    """Straight from point to point, sampled as ``smooth_line`` is, so the width can change on
    the way."""

    places = [index + np.arange(steps) / steps for index, steps in enumerate(
        np.clip(np.ceil(np.linalg.norm(np.diff(points, axis=0), axis=1) / spacing), 1, 2000).astype(int))]
    at = np.append(np.concatenate(places), float(len(points) - 1))
    each = np.arange(len(points))
    return np.column_stack([np.interp(at, each, points[:, axis]) for axis in (0, 1)]), at


def _stroke_shape(stroke: Mapping[str, object], number: int):
    """One stroke as a filled Qt path, or None when it has no size."""

    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QPainterPath, QPolygonF

    what = f"Stroke {number}"
    points = _numbers(stroke.get("points"), f"{what}'s points")
    if points.ndim != 2 or points.shape[1] != 2 or not 1 <= len(points) <= MAX_STROKE_POINTS:
        raise TattooDesignError(f"{what} needs 1 to {MAX_STROKE_POINTS} points of [x, y].")
    if np.abs(points).max() > MAX_CANVAS * 4:
        raise TattooDesignError(f"{what} lies far outside the canvas.")
    closed = bool(stroke.get("closed")) or bool(stroke.get("fill"))
    keep = np.append(True, np.linalg.norm(np.diff(points, axis=0), axis=1) > 1e-6)
    width = stroke.get("width", 8.0)
    widths = _numbers(width, f"{what}'s width")
    if widths.ndim > 1 or (widths.ndim == 1 and len(widths) != len(points)):
        raise TattooDesignError(f"{what}'s width must be one number, or one for each point.")
    widths = np.broadcast_to(widths, (len(points),)).astype(np.float64)[keep]
    if widths.min() < 0 or widths.max() > MAX_CANVAS:
        raise TattooDesignError(f"{what}'s width must be from 0 to {MAX_CANVAS}.")
    points = points[keep]
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.WindingFill)
    if len(points) == 1:
        if widths[0] > 0:
            path.addEllipse(QPointF(*points[0]), widths[0] / 2, widths[0] / 2)
        return path
    if stroke.get("smooth", True) and len(points) > 2:
        line, places = smooth_line(points, closed, 2.0)
    else:
        line, places = straight_line(np.vstack([points, points[:1]]) if closed else points, 2.0)
    if stroke.get("fill"):
        path.addPolygon(QPolygonF([QPointF(x, y) for x, y in line]))
        path.closeSubpath()
        return path
    ends = np.append(widths, widths[0]) if closed else widths
    sizes = np.interp(places, np.arange(len(ends)), ends)
    taper = _numbers(stroke.get("taper", 0.0), f"{what}'s taper")
    if taper.ndim > 1 or (taper.ndim == 1 and len(taper) != 2) or taper.min() < 0 or taper.max() > 1:
        raise TattooDesignError(f"{what}'s taper must be from 0 to 1, or two such numbers: its start and its end.")
    if not closed and taper.max() > 0:
        start, end = np.broadcast_to(taper, (2,))
        along = np.append(0.0, np.cumsum(np.linalg.norm(np.diff(line, axis=0), axis=1)))
        along /= max(along[-1], 1e-9)
        for part, share in ((along, start), (1.0 - along, end)):
            if share > 0:
                sizes = sizes * np.sin(np.clip(part / share, 0.0, 1.0) * math.pi / 2)
    _add_ribbon(path, line, sizes / 2)
    return path


def _add_ribbon(path, line: np.ndarray, radii: np.ndarray) -> None:
    """Round dots along the line and the flat sides between them, all turned the same way so
    that together they fill as one shape."""

    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QPolygonF

    for index, ((x, y), radius) in enumerate(zip(line, radii)):
        if radius > 0.02:
            path.addEllipse(QPointF(x, y), radius, radius)
        if index == 0:
            continue
        (x0, y0), before = line[index - 1], radii[index - 1]
        length = math.hypot(x - x0, y - y0)
        if length < 1e-9 or max(radius, before) <= 0.02:
            continue
        nx, ny = -(y - y0) / length, (x - x0) / length
        side = [QPointF(x0 + nx * before, y0 + ny * before), QPointF(x0 - nx * before, y0 - ny * before),
                QPointF(x - nx * radius, y - ny * radius), QPointF(x + nx * radius, y + ny * radius)]
        path.addPolygon(QPolygonF([*side, side[0]]))


def draw_design(svg: str | None, strokes: Sequence[Mapping[str, object]] | None, *, width: int = 1024,
                height: int = 1024) -> Drawing:
    """The drawing on a ``width`` by ``height`` see-through canvas. The SVG is fitted to it."""

    from PySide6.QtCore import QByteArray, QRectF, Qt
    from PySide6.QtGui import QColor, QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer

    width, height = int(width), int(height)
    if not (MIN_CANVAS <= width <= MAX_CANVAS and MIN_CANVAS <= height <= MAX_CANVAS):
        raise TattooDesignError(f"The canvas must be {MIN_CANVAS} to {MAX_CANVAS} pixels on each side.")
    strokes = list(strokes or ())
    if not svg and not strokes:
        raise TattooDesignError("Give the drawing an svg, strokes or both.")
    if len(strokes) > MAX_STROKES:
        raise TattooDesignError(f"One drawing takes at most {MAX_STROKES} strokes.")
    notes: tuple[str, ...] = ()
    image = QImage(width, height, QImage.Format.Format_RGBA8888_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    renderer = None
    if svg:
        data, size, notes = read_svg(svg, width, height)
        renderer = QSvgRenderer(QByteArray(data))
        if not renderer.isValid():
            raise TattooDesignError("The SVG could not be drawn.")
        fit = min(width / size[0], height / size[1])
        across, down = size[0] * fit, size[1] * fit
        target = QRectF((width - across) / 2, (height - down) / 2, across, down)
    shapes = [_stroke_shape(stroke, number) for number, stroke in enumerate(strokes, 1)]
    if sum(shape.elementCount() for shape in shapes) > _MAX_SAMPLES * 20:
        raise TattooDesignError("These strokes are too long to draw at once.")
    painter = QPainter(image)
    try:
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing
                               | QPainter.RenderHint.SmoothPixmapTransform)
        if renderer is not None:
            renderer.render(painter, target)
        for number, (stroke, shape) in enumerate(zip(strokes, shapes), 1):
            colour = QColor(str(stroke.get("colour") or "#000000"))
            strength = float(_numbers(stroke.get("strength", 1.0), f"Stroke {number}'s strength"))
            if not colour.isValid() or not 0.0 <= strength <= 1.0:
                raise TattooDesignError(f"Stroke {number} needs a colour like #1a1a1a and a strength from 0 to 1.")
            erase = bool(stroke.get("erase"))
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationOut if erase
                                       else QPainter.CompositionMode.CompositionMode_SourceOver)
            colour.setAlphaF(strength)
            painter.fillPath(shape, colour)
    finally:
        painter.end()
    straight = image.convertToFormat(QImage.Format.Format_RGBA8888)
    rows = np.frombuffer(straight.constBits(), np.uint8).reshape(height, straight.bytesPerLine())
    return Drawing(rows[:, :width * 4].reshape(height, width, 4).copy(), notes)


__all__ = ["Drawing", "MAX_CANVAS", "MIN_CANVAS", "TattooDesignError", "draw_design", "installed_fonts", "read_svg",
           "smooth_line", "straight_line"]
