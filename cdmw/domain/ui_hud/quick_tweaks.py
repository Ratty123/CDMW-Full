"""Guided HUD Quick-Tweaks and `Start from...` presets, expressed as plain CSS deltas.

Each `TweakTarget` is one HUD block and the shipped rule that positions it, for
example the minimap's ``.minimap-hud`` in ``minimaphudview2.css``. A `TweakState`
(hidden, opacity, scale, offset, scale anchor) becomes ordinary `CssEdit`s on that
rule, so a tweak is exactly as reviewable, mergeable and rebaseable as a hand edit:

- hidden: ``display: none``;
- opacity: ``opacity``;
- scale: ``scale-x`` / ``scale-y`` (the game's own transform shorthands) and,
  when chosen, ``transform-origin`` at one of nine anchors;
- offset: moves the rule's own pixel ``left``/``right`` and ``top``/``bottom``
  values; a rule positioned in percent gets a ``margin-left`` / ``margin-top``.

Text tweaks scale every pixel ``font-size`` of the shared font classes in
``cdcommon_font.css`` and can swap one text colour or the ``Basefont`` family.
Safe-zone tweaks set the ``max-width`` of ``.ui-view-max-size`` and
``.ui-view-max-size-21-9`` in ``gamecommon.css`` (shipped 3000px and 2520px).

The selectors were read from the game's `dlc_01` files; a `real_game` test checks
that every one still exists. None of this has been confirmed in game: the studio
labels tweaks and presets experimental.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Callable, Iterable, Mapping, Optional

from cdmw.domain.ui_hud.css_delta import CssEdit
from cdmw.domain.ui_hud.css_document import CssDocument

__all__ = [
    "ANCHORS",
    "FONT_FILE",
    "PRESETS",
    "SAFE_ZONE_CHOICES",
    "SAFE_ZONE_FILE",
    "TWEAK_TARGETS",
    "HudPreset",
    "TextTweak",
    "TweakState",
    "TweakTarget",
    "managed_keys",
    "preset_by_id",
    "safe_zone_edits",
    "target_by_id",
    "text_edits",
    "tweak_edits",
]

ANCHORS = {
    "left-top": "0% 0%", "center-top": "50% 0%", "right-top": "100% 0%",
    "left-mid": "0% 50%", "center-mid": "50% 50%", "right-mid": "100% 50%",
    "left-bot": "0% 100%", "center-bot": "50% 100%", "right-bot": "100% 100%",
}

PLAY = "ui/xml/gamemain/play/"
FONT_FILE = "ui/xml/gamemain/template/cdcommon_font.css"
SAFE_ZONE_FILE = "ui/xml/gamecommon.css"
SAFE_ZONE_SELECTORS = (".ui-view-max-size", ".ui-view-max-size-21-9")
#: (id, label, max-width) for both safe-zone rules; "" keeps the shipped value.
SAFE_ZONE_CHOICES = (
    ("shipped", "As shipped (3000px / 21:9 at 2520px)", ""),
    ("16x9", "Keep the HUD at 16:9 (1920px)", "1920px"),
    ("21x9", "Keep the HUD at 21:9 (2520px)", "2520px"),
    ("32x9", "Spread the HUD to 32:9 (3840px)", "3840px"),
    ("full", "Use the full screen width", "100%"),
)
FONT_FAMILIES = ("Basefont", "CreditFont", "MinigameFont")


@dataclass(frozen=True, slots=True)
class TweakTarget:
    id: str
    label: str
    file: str
    selector: str
    view: str  # the HUD view's base name, used by the canvas

    @property
    def path(self) -> tuple[str, ...]:
        return (self.selector,)


TWEAK_TARGETS = (
    TweakTarget("minimap", "Minimap", PLAY + "minimaphudview2.css", ".minimap-hud", "minimaphudview2"),
    TweakTarget("quest", "Quest tracker", "ui/xml/gamemain/template/cdcommon.css", "#QuestHudWrap", "minimaphudview2"),
    TweakTarget("gauges", "Health and stamina gauges", PLAY + "statusgaugeview2.css", ".status-gauge-container",
                "statusgaugeview2"),
    TweakTarget("quickslots", "Item quick slots", PLAY + "itemquickslotview2.css", ".quickslot-item-list-section",
                "itemquickslotview2"),
    TweakTarget("crosshair", "Crosshair", PLAY + "crosshairautotargetingview.css", ".crosshair-circle-wrap",
                "crosshairautotargetingview"),
    TweakTarget("boss", "Boss health bar", PLAY + "bossnametagview.css", ".boss-tag-wrap", "bossnametagview"),
    TweakTarget("guide", "Play guide panel", PLAY + "hudview2.css", "#PlayGuideHudWrap", "hudview2"),
)

_PX = re.compile(r"^(-?\d+(?:\.\d+)?)(px)?$")


def target_by_id(target_id: str) -> Optional[TweakTarget]:
    return next((target for target in TWEAK_TARGETS if target.id == target_id), None)


@dataclass(frozen=True, slots=True)
class TweakState:
    hidden: bool = False
    opacity: float = 1.0
    scale: float = 1.0
    dx: int = 0
    dy: int = 0
    anchor: str = ""

    @property
    def is_default(self) -> bool:
        return self == TweakState()

    def to_data(self) -> dict:
        return {key: value for key, value in asdict(self).items() if value != getattr(TweakState(), key)}

    @classmethod
    def from_data(cls, data: Mapping[str, object]) -> "TweakState":
        def number(name, default, kind=float):
            value = data.get(name, default)
            try:
                return kind(value)
            except (TypeError, ValueError):
                return default

        anchor = str(data.get("anchor") or "")
        return cls(bool(data.get("hidden", False)), max(0.0, min(1.0, number("opacity", 1.0))),
                   max(0.1, min(4.0, number("scale", 1.0))), number("dx", 0, int), number("dy", 0, int),
                   anchor if anchor in ANCHORS else "")


def _fmt(value: float) -> str:
    text = f"{value:.3f}".rstrip("0").rstrip(".")
    return text if text not in {"", "-0"} else "0"


def _px(value: Optional[str]) -> Optional[float]:
    match = _PX.match(str(value or "").strip())
    return float(match.group(1)) if match else None


def tweak_edits(target: TweakTarget, state: TweakState, document: Optional[CssDocument]) -> list[CssEdit]:
    """The edits for `state` on `target`'s rule; `document` is the shipped stylesheet."""

    block = document.find(target.path) if document is not None else None
    shipped = block.properties() if block is not None else {}
    edits: list[CssEdit] = []

    def put(name: str, value: str) -> None:
        if shipped.get(name) != value:
            edits.append(CssEdit(target.file, target.path, name, value))

    if state.hidden:
        put("display", "none")
    if abs(state.opacity - 1.0) > 1e-6:
        put("opacity", _fmt(state.opacity))
    if abs(state.scale - 1.0) > 1e-6:
        put("scale-x", _fmt(state.scale))
        put("scale-y", _fmt(state.scale))
    if state.anchor:
        put("transform-origin", ANCHORS[state.anchor])
    for delta, near, far, margin in ((state.dx, "left", "right", "margin-left"), (state.dy, "top", "bottom", "margin-top")):
        if not delta:
            continue
        near_px, far_px = _px(shipped.get(near)), _px(shipped.get(far))
        if near_px is not None:
            put(near, f"{_fmt(near_px + delta)}px")
        elif far_px is not None:
            put(far, f"{_fmt(far_px - delta)}px")
        else:
            base = _px(shipped.get(margin)) or 0.0
            put(margin, f"{_fmt(base + delta)}px")
    return edits


def managed_keys(target: TweakTarget) -> set[tuple[str, tuple[str, ...], str]]:
    names = ("display", "opacity", "scale-x", "scale-y", "transform-origin", "left", "right", "top", "bottom",
             "margin-left", "margin-top")
    return {(target.file, target.path, name) for name in names}


@dataclass(frozen=True, slots=True)
class TextTweak:
    scale: float = 1.0
    colour_from: str = ""
    colour_to: str = ""
    family: str = ""

    @property
    def is_default(self) -> bool:
        return abs(self.scale - 1.0) < 1e-6 and not (self.colour_from and self.colour_to) and not self.family

    def to_data(self) -> dict:
        return {key: value for key, value in asdict(self).items() if value != getattr(TextTweak(), key)}

    @classmethod
    def from_data(cls, data: Mapping[str, object]) -> "TextTweak":
        try:
            scale = max(0.5, min(2.0, float(data.get("scale", 1.0))))
        except (TypeError, ValueError):
            scale = 1.0
        family = str(data.get("family") or "")
        return cls(scale, str(data.get("colour_from") or ""), str(data.get("colour_to") or ""),
                   family if family in FONT_FAMILIES else "")


_COLOUR = re.compile(r"^#[0-9a-fA-F]{3,8}$")


def text_edits(tweak: TextTweak, document: Optional[CssDocument]) -> list[CssEdit]:
    """Edits over every font class of `cdcommon_font.css` (the shipped document is needed)."""

    if document is None:
        return []
    edits: list[CssEdit] = []
    colour_to = tweak.colour_to.strip()
    colour_from = tweak.colour_from.strip().lower()
    if colour_to and not _COLOUR.match(colour_to):
        raise ValueError(f"{colour_to!r} is not a #rrggbb colour")
    for path, occurrences, block in document.walk():
        if block.is_at_rule or len(path) != 1:
            continue
        values = block.properties()
        size = _px(values.get("font-size"))
        if size is not None and abs(tweak.scale - 1.0) > 1e-6:
            edits.append(CssEdit(FONT_FILE, path, "font-size", f"{_fmt(round(size * tweak.scale, 1))}px", occurrences))
        if colour_from and colour_to and values.get("color", "").lower() == colour_from:
            edits.append(CssEdit(FONT_FILE, path, "color", colour_to, occurrences))
        if tweak.family and values.get("font-family") == "Basefont" and tweak.family != "Basefont":
            edits.append(CssEdit(FONT_FILE, path, "font-family", tweak.family, occurrences))
    return edits


def text_colours(document: Optional[CssDocument]) -> list[str]:
    """The text colours the font classes use, most used first."""

    counts: dict[str, int] = {}
    if document is not None:
        for _path, _occurrences, block in document.walk():
            colour = (block.get("color") or "").lower()
            if _COLOUR.match(colour):
                counts[colour] = counts.get(colour, 0) + 1
    return sorted(counts, key=lambda colour: (-counts[colour], colour))


def safe_zone_edits(choice: str) -> list[CssEdit]:
    width = next((value for key, _label, value in SAFE_ZONE_CHOICES if key == choice), "")
    if not width:
        return []
    return [CssEdit(SAFE_ZONE_FILE, (selector,), "max-width", width) for selector in SAFE_ZONE_SELECTORS]


def safe_zone_keys() -> set[tuple[str, tuple[str, ...], str]]:
    return {(SAFE_ZONE_FILE, (selector,), "max-width") for selector in SAFE_ZONE_SELECTORS}


def text_keys(document: Optional[CssDocument]) -> set[tuple[str, tuple[str, ...], str]]:
    keys = set()
    if document is not None:
        for path, _occurrences, block in document.walk():
            if len(path) == 1 and not block.is_at_rule:
                for name in ("font-size", "color", "font-family"):
                    keys.add((FONT_FILE, path, name))
    return keys


@dataclass(frozen=True, slots=True)
class HudPreset:
    id: str
    label: str
    description: str
    tweaks: Mapping[str, TweakState] = field(default_factory=dict)
    text: TextTweak = TextTweak()
    safe_zone: str = ""


PRESETS = (
    HudPreset("minimal", "Minimal HUD",
              "Hides the quest tracker and play guide, and fades the minimap and gauges a little.",
              {"quest": TweakState(hidden=True), "guide": TweakState(hidden=True),
               "minimap": TweakState(opacity=0.8), "gauges": TweakState(opacity=0.85)}),
    HudPreset("compact", "Compact HUD", "Shrinks the minimap, gauges, quick slots and boss bar to 85%.",
              {"minimap": TweakState(scale=0.85, anchor="left-bot"),
               "gauges": TweakState(scale=0.85, anchor="left-bot"),
               "quickslots": TweakState(scale=0.85), "boss": TweakState(scale=0.85, anchor="center-top")}),
    HudPreset("ultrawide_21x9", "Ultrawide: HUD at 21:9",
              "Keeps HUD blocks inside a centred 21:9 area on wider screens.", safe_zone="21x9"),
    HudPreset("ultrawide_16x9", "Ultrawide: HUD at 16:9",
              "Keeps HUD blocks inside a centred 16:9 area on ultrawide and super-ultrawide screens.",
              safe_zone="16x9"),
    HudPreset("large_text", "Larger text", "Raises every shared interface font size by 15%.",
              text=TextTweak(scale=1.15)),
    HudPreset("no_crosshair", "No crosshair", "Hides the centre crosshair circle.",
              {"crosshair": TweakState(hidden=True)}),
)


def preset_by_id(preset_id: str) -> Optional[HudPreset]:
    return next((preset for preset in PRESETS if preset.id == preset_id), None)


def preset_edits(preset: HudPreset, read_document: Callable[[str], Optional[CssDocument]]) -> list[CssEdit]:
    edits: list[CssEdit] = []
    for target_id, state in preset.tweaks.items():
        target = target_by_id(target_id)
        if target is not None:
            edits.extend(tweak_edits(target, state, read_document(target.file)))
    if not preset.text.is_default:
        edits.extend(text_edits(preset.text, read_document(FONT_FILE)))
    edits.extend(safe_zone_edits(preset.safe_zone))
    return edits


def preset_tweak_data(preset: HudPreset) -> dict[str, dict]:
    data = {target_id: state.to_data() for target_id, state in preset.tweaks.items()}
    if not preset.text.is_default:
        data["text"] = preset.text.to_data()
    if preset.safe_zone:
        data["safe_zone"] = {"choice": preset.safe_zone}
    return data


def all_target_files() -> Iterable[str]:
    return tuple(dict.fromkeys([target.file for target in TWEAK_TARGETS] + [FONT_FILE, SAFE_ZONE_FILE]))
