"""Approximate 2D layout of HUD components for the HUD Canvas (pure, no Qt).

The canvas places the Quick-Tweak targets (minimap, gauges, quick slots, crosshair,
boss bar, quest tracker, play guide) on a chosen screen shape. It is an *approximate
layout preview*: it models only the CSS the targets' own rules use, on a 1920x1080
logical reference, and nothing here is evidence of how the game draws its HUD.

Model:

- **Reference.** The game sizes its UI for 1080 lines. A viewport of W x H pixels is
  ``H / 1080`` times the reference, so its logical size is ``W * 1080 / H`` x 1080
  (16:9 1920x1080, 16:10 1728x1080, 21:9 2560x1080, 32:9 3840x1080).
- **Frame.** HUD views sit in a safe-zone frame centred on the screen: the full screen,
  `.ui-view-max-size` (100% wide, ``max-width`` 3000px) or `.ui-view-max-size-21-9`
  (``max-width`` 2520px, ``max-height`` 1080px). The values come from the shipped
  `gamecommon.css` plus the recipe's edits, so the safe-zone tweak moves the guides.
- **Boxes.** ``position: absolute`` with ``left``/``right``/``top``/``bottom`` and
  ``width``/``height`` (px or % of the frame, ``auto`` falls back to a placeholder
  size), ``min-``/``max-`` sizes, ``margin-left``/``margin-top``, ``translate-x``/
  ``translate-y`` or ``transform: translate(x, y)`` (% of the box itself),
  ``scale-x``/``scale-y`` about ``transform-origin`` (the nine ``ui-scale-*`` anchors
  are ``0%``/``50%``/``100%`` pairs), ``opacity`` and ``display: none``.
- **Flex.** `flex_boxes` lays out child sizes in a ``row`` or ``column`` with
  ``justify-content`` start, end, center or space-between. The canvas draws only each
  component's own box, so this is a building block, not yet a drawn sub-layout.

Anything else (other properties, the C++ runtime's visibility states, `@material-param`
shaders, fonts' real metrics) is outside the model and listed in a box's `notes`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Callable, Iterable, Mapping, Optional, Sequence

from cdmw.domain.ui_hud.css_delta import CssEdit

__all__ = [
    "FRAMES",
    "REFERENCE_HEIGHT",
    "VIEWPORTS",
    "Frame",
    "HudBox",
    "HudLayout",
    "HudTarget",
    "Rect",
    "Viewport",
    "box_for",
    "effective_properties",
    "flex_boxes",
    "frame_for",
    "hud_boxes",
    "moved_state",
    "parse_length",
    "scaled_state",
    "viewport_by_id",
]

REFERENCE_HEIGHT = 1080.0
PLACEHOLDER = (220.0, 90.0)


@dataclass(frozen=True, slots=True)
class Viewport:
    id: str
    label: str
    width: int
    height: int

    @property
    def scale(self) -> float:
        return self.height / REFERENCE_HEIGHT

    @property
    def logical_width(self) -> float:
        return self.width / self.scale

    @property
    def logical_height(self) -> float:
        return REFERENCE_HEIGHT


VIEWPORTS = (
    Viewport("16:9", "16:9 (1920 x 1080)", 1920, 1080),
    Viewport("16:10", "16:10 (1920 x 1200)", 1920, 1200),
    Viewport("21:9", "21:9 (2560 x 1080)", 2560, 1080),
    Viewport("32:9", "32:9 (5120 x 1440)", 5120, 1440),
)

#: Frame ids: the safe-zone rule each one reads from `gamecommon.css` ("" = full screen).
FRAMES = (
    ("screen", "Full screen", ""),
    ("max-size", ".ui-view-max-size", ".ui-view-max-size"),
    ("max-size-21-9", ".ui-view-max-size-21-9", ".ui-view-max-size-21-9"),
)


def viewport_by_id(viewport_id: str) -> Viewport:
    return next((viewport for viewport in VIEWPORTS if viewport.id == viewport_id), VIEWPORTS[0])


@dataclass(frozen=True, slots=True)
class Rect:
    x: float
    y: float
    w: float
    h: float

    @property
    def right(self) -> float:
        return self.x + self.w

    @property
    def bottom(self) -> float:
        return self.y + self.h

    @property
    def center(self) -> tuple[float, float]:
        return (self.x + self.w / 2.0, self.y + self.h / 2.0)

    def moved(self, dx: float, dy: float) -> "Rect":
        return Rect(self.x + dx, self.y + dy, self.w, self.h)

    def contains(self, x: float, y: float) -> bool:
        return self.x <= x <= self.right and self.y <= y <= self.bottom

    def rounded(self) -> tuple[float, float, float, float]:
        return (round(self.x, 3), round(self.y, 3), round(self.w, 3), round(self.h, 3))


_NUMBER = r"-?\d+(?:\.\d+)?"
_LENGTH = re.compile(rf"^({_NUMBER})(px|%)?$")
_TRANSLATE = re.compile(rf"translate\(\s*({_NUMBER}(?:px|%)?)\s*(?:,\s*({_NUMBER}(?:px|%)?)\s*)?\)", re.I)


def parse_length(value: Optional[str], reference: float) -> Optional[float]:
    """``"40px"``, ``"40"`` or ``"25%"`` (of `reference`) in logical px; None for auto or unknown."""

    match = _LENGTH.match(str(value or "").strip().lower())
    if not match:
        return None
    number = float(match.group(1))
    return number * reference / 100.0 if match.group(2) == "%" else number


def _float(value: Optional[str], default: float) -> float:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return default


def _origin(value: Optional[str]) -> tuple[float, float]:
    parts = str(value or "").replace(",", " ").split()
    words = {"left": 0.0, "top": 0.0, "center": 0.5, "right": 1.0, "bottom": 1.0}
    out = []
    for part in parts[:2]:
        part = part.lower()
        if part in words:
            out.append(words[part])
        else:
            length = parse_length(part, 1.0)
            out.append(length if part.endswith("%") and length is not None else 0.5)
    while len(out) < 2:
        out.append(0.5)
    return out[0], out[1]


@dataclass(frozen=True, slots=True)
class Frame:
    viewport: Viewport
    screen: Rect
    rect: Rect
    frame_id: str = "max-size"


def effective_properties(shipped: Mapping[str, str], edits: Iterable[CssEdit], file: str,
                         path: tuple) -> dict[str, str]:
    """`shipped` with the recipe's edits of (file, path) laid over it, in edit order."""

    out = dict(shipped)
    for edit in edits:
        if edit.file == file and tuple(edit.path) == tuple(path):
            if edit.value is None:
                out.pop(edit.property, None)
            else:
                out[edit.property] = str(edit.value)
    return out


def frame_for(viewport: Viewport, frame_id: str, rule: Mapping[str, str]) -> Frame:
    """The safe-zone frame centred on the logical screen; `rule` is that frame's properties."""

    screen = Rect(0.0, 0.0, viewport.logical_width, viewport.logical_height)
    if frame_id == "screen" or not rule:
        return Frame(viewport, screen, screen, frame_id)
    width = parse_length(rule.get("width"), screen.w) or screen.w
    height = parse_length(rule.get("height"), screen.h) or screen.h
    max_width = parse_length(rule.get("max-width"), screen.w)
    max_height = parse_length(rule.get("max-height"), screen.h)
    if max_width is not None:
        width = min(width, max_width)
    if max_height is not None:
        height = min(height, max_height)
    rect = Rect((screen.w - width) / 2.0, (screen.h - height) / 2.0, width, height)
    return Frame(viewport, screen, rect, frame_id)


@dataclass(frozen=True, slots=True)
class HudBox:
    id: str
    label: str
    rect: Rect                 # after translate and scale, in logical px
    layout_rect: Rect          # before scale (the CSS box)
    visible: bool = True
    opacity: float = 1.0
    scale: tuple[float, float] = (1.0, 1.0)
    origin: tuple[float, float] = (0.5, 0.5)
    sprite: str = ""
    notes: tuple[str, ...] = ()


def _size(props: Mapping[str, str], name: str, reference: float, fallback: float, notes: list) -> float:
    value = parse_length(props.get(name), reference)
    if value is None:
        if props.get(name) not in (None, "", "auto"):
            notes.append(f"{name}: {props[name]} is not modelled")
        value = fallback
        notes.append(f"{name} is auto: a placeholder size is drawn")
    low = parse_length(props.get(f"min-{name}"), reference)
    high = parse_length(props.get(f"max-{name}"), reference)
    if low is not None:
        value = max(value, low)
    if high is not None:
        value = min(value, high)
    return value


def box_for(box_id: str, label: str, props: Mapping[str, str], parent: Rect, *,
            placeholder: tuple[float, float] = PLACEHOLDER, sprite: str = "") -> HudBox:
    notes: list[str] = []
    width = _size(props, "width", parent.w, placeholder[0], notes)
    height = _size(props, "height", parent.h, placeholder[1], notes)
    left = parse_length(props.get("left"), parent.w)
    right = parse_length(props.get("right"), parent.w)
    top = parse_length(props.get("top"), parent.h)
    bottom = parse_length(props.get("bottom"), parent.h)
    if left is not None:
        x = parent.x + left
    elif right is not None:
        x = parent.right - right - width
    else:
        x = parent.x
    if top is not None:
        y = parent.y + top
    elif bottom is not None:
        y = parent.bottom - bottom - height
    else:
        y = parent.y
    x += parse_length(props.get("margin-left"), parent.w) or 0.0
    y += parse_length(props.get("margin-top"), parent.h) or 0.0
    tx = parse_length(props.get("translate-x"), width)
    ty = parse_length(props.get("translate-y"), height)
    match = _TRANSLATE.search(str(props.get("transform") or ""))
    if match:
        tx = parse_length(match.group(1), width) if tx is None else tx
        ty = parse_length(match.group(2) or "0", height) if ty is None else ty
    x += tx or 0.0
    y += ty or 0.0
    layout = Rect(x, y, width, height)
    sx = _float(props.get("scale-x"), 1.0)
    sy = _float(props.get("scale-y"), 1.0)
    origin = _origin(props.get("transform-origin"))
    ox, oy = x + width * origin[0], y + height * origin[1]
    scaled = Rect(ox - (ox - x) * sx, oy - (oy - y) * sy, width * sx, height * sy)
    display = str(props.get("display") or "").strip().lower()
    visible = display not in ("none", "!none")
    opacity = max(0.0, min(1.0, _float(props.get("opacity"), 1.0)))
    return HudBox(box_id, label, scaled, layout, visible, opacity, (sx, sy), origin, sprite, tuple(notes))


def flex_boxes(container: Rect, sizes: Sequence[tuple[float, float]], *, direction: str = "row",
               justify: str = "flex-start", gap: float = 0.0) -> list[Rect]:
    """Child boxes of a flex container (no wrapping, no grow or shrink)."""

    column = direction.startswith("column")
    main = container.h if column else container.w
    lengths = [size[1] if column else size[0] for size in sizes]
    used = sum(lengths) + gap * max(0, len(sizes) - 1)
    free = max(0.0, main - used)
    spacing = gap
    start = 0.0
    if justify in ("flex-end", "end"):
        start = free
    elif justify == "center":
        start = free / 2.0
    elif justify == "space-between" and len(sizes) > 1:
        spacing = gap + free / (len(sizes) - 1)
    out = []
    offset = start
    for (w, h), length in zip(sizes, lengths):
        if column:
            out.append(Rect(container.x, container.y + offset, w, h))
        else:
            out.append(Rect(container.x + offset, container.y, w, h))
        offset += length + spacing
    if direction.endswith("-reverse"):
        mirrored = []
        for rect in out:
            if column:
                mirrored.append(Rect(rect.x, container.bottom - (rect.y - container.y) - rect.h, rect.w, rect.h))
            else:
                mirrored.append(Rect(container.right - (rect.x - container.x) - rect.w, rect.y, rect.w, rect.h))
        out = mirrored
    return out


@dataclass(frozen=True, slots=True)
class HudTarget:
    id: str
    label: str
    file: str
    path: tuple


@dataclass
class HudLayout:
    frame: Frame
    boxes: list = field(default_factory=list)
    missing: list = field(default_factory=list)

    def box(self, box_id: str) -> Optional[HudBox]:
        return next((box for box in self.boxes if box.id == box_id), None)

    def hit(self, x: float, y: float) -> Optional[HudBox]:
        """The topmost visible box under a logical point (later boxes are drawn on top)."""

        for box in reversed(self.boxes):
            if box.visible and box.rect.contains(x, y):
                return box
        return None


def hud_boxes(viewport: Viewport, targets: Iterable, properties: Callable[[str, tuple], Optional[Mapping[str, str]]],
              edits: Sequence[CssEdit], *, frame_id: str = "max-size", safe_zone_file: str = "",
              sprites: Optional[Mapping[str, str]] = None) -> HudLayout:
    """Every target's box on `viewport`. `properties(file, path)` returns the shipped
    rule's properties (None when the rule is not in the game files)."""

    frame_rule = {}
    selector = dict((key, sel) for key, _label, sel in FRAMES).get(frame_id, "")
    if selector and safe_zone_file:
        frame_rule = effective_properties(properties(safe_zone_file, (selector,)) or {}, edits,
                                          safe_zone_file, (selector,))
    frame = frame_for(viewport, frame_id, frame_rule)
    layout = HudLayout(frame)
    for target in targets:
        shipped = properties(target.file, tuple(target.path))
        if shipped is None:
            layout.missing.append(target.id)
            shipped = {}
        props = effective_properties(shipped, edits, target.file, tuple(target.path))
        layout.boxes.append(box_for(target.id, target.label, props, frame.rect,
                                    sprite=(sprites or {}).get(target.id, "")))
    return layout


def moved_state(state, dx: float, dy: float):
    """A Quick-Tweak state moved by (dx, dy) logical px, rounded to whole px."""

    return replace(state, dx=int(round(state.dx + dx)), dy=int(round(state.dy + dy)))


def scaled_state(state, factor: float):
    """A Quick-Tweak state scaled by `factor`, kept in the tweak's 0.1-4.0 range at 0.05 steps."""

    value = max(0.1, min(4.0, round(state.scale * factor / 0.05) * 0.05))
    return replace(state, scale=round(value, 2))
