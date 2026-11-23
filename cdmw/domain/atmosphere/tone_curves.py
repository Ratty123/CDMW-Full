"""Approximate tonemapping and colour-grading maths for the studio's 2D preview.

**Approximate, by design.** These are the published forms of the three filmic
curves the presets parameterise (``AcesFilmicToneMappingParam``: the
Narkowicz ACES fit; ``HableFilmicToneMappingParam``: Hable's Uncharted 2
curve; ``GTToneMappingParam``: Uchimura's GT curve) plus an ASC-CDL style
slope/offset/power grade, saturation and contrast. The game's shaders have not
been read for this, so a preview drawn here shows the *direction* of an edit
on a gradient or a screenshot. It does not show volumetric sky, fog, cloud or
ocean behaviour, local tonemapping, eye adaptation, or the game's real
pipeline order, and it proves nothing about how the game will look.

Everything here is pure Python on floats; the UI layer applies it to pixels.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Mapping, Sequence

ACES = "aces"
HABLE = "hable"
GT = "gt"
CURVES: tuple[tuple[str, str], ...] = ((ACES, "ACES filmic"), (HABLE, "Hable filmic"), (GT, "GT (Uchimura)"))

#: Published defaults, used for any parameter a preset does not set.
ACES_DEFAULTS = {"_aa": 2.51, "_bb": 0.03, "_cc": 2.43, "_dd": 0.59, "_ee": 0.14}
HABLE_DEFAULTS = {"_a": 0.15, "_b": 0.50, "_c": 0.10, "_d": 0.20, "_e": 0.02, "_f": 0.30, "_w": 11.2,
                  "_exposureBias": 2.0}
GT_DEFAULTS = {"_maxDisplayBrightness": 1.0, "_contrast": 1.0, "_linearSectionStart": 0.22,
               "_linearSectionLength": 0.4, "_black": 1.33, "_pedestal": 0.0}
CURVE_TYPES = {ACES: "AcesFilmicToneMappingParam", HABLE: "HableFilmicToneMappingParam",
               GT: "GTToneMappingParam"}
_DEFAULTS = {ACES: ACES_DEFAULTS, HABLE: HABLE_DEFAULTS, GT: GT_DEFAULTS}


def _clamp01(value: float) -> float:
    return 0.0 if value < 0.0 else 1.0 if value > 1.0 else value


def aces(x: float, p: Mapping[str, float] = ACES_DEFAULTS) -> float:
    x = max(0.0, x)
    denominator = x * (p["_cc"] * x + p["_dd"]) + p["_ee"]
    return _clamp01(x * (p["_aa"] * x + p["_bb"]) / denominator) if denominator else 0.0


def _hable_raw(x: float, p: Mapping[str, float]) -> float:
    a, b, c, d, e, f = p["_a"], p["_b"], p["_c"], p["_d"], p["_e"], p["_f"]
    denominator = x * (a * x + b) + d * f
    if not denominator:
        return 0.0
    return (x * (a * x + c * b) + d * e) / denominator - (e / f if f else 0.0)


def hable(x: float, p: Mapping[str, float] = HABLE_DEFAULTS) -> float:
    white = _hable_raw(p["_w"], p)
    if not white:
        return 0.0
    return _clamp01(_hable_raw(max(0.0, x) * p["_exposureBias"], p) / white)


def gt(x: float, p: Mapping[str, float] = GT_DEFAULTS) -> float:
    big_p, a, m, l, c, b = (p["_maxDisplayBrightness"], p["_contrast"], p["_linearSectionStart"],
                            p["_linearSectionLength"], p["_black"], p["_pedestal"])
    x = max(0.0, x)
    l0 = ((big_p - m) * l) / a if a else 0.0
    s0 = m + l0
    s1 = m + a * l0
    c2 = (a * big_p) / (big_p - s1) if big_p != s1 else 0.0
    cp = -c2 / big_p if big_p else 0.0
    w0 = 1.0 - _smoothstep(0.0, m, x)
    w2 = 1.0 if x >= s0 else 0.0
    w1 = 1.0 - w0 - w2
    toe = m * (x / m) ** c + b if m > 0 else 0.0
    linear = m + a * (x - m)
    shoulder = big_p - (big_p - s1) * math.exp(cp * (x - s0))
    return _clamp01(toe * w0 + linear * w1 + shoulder * w2)


def _smoothstep(edge0: float, edge1: float, x: float) -> float:
    if edge1 == edge0:
        return 1.0 if x >= edge1 else 0.0
    t = _clamp01((x - edge0) / (edge1 - edge0))
    return t * t * (3.0 - 2.0 * t)


_FUNCTIONS = {ACES: aces, HABLE: hable, GT: gt}


def curve_parameters(curve: str, stored: Mapping[str, object]) -> dict[str, float]:
    """The curve's parameters: what the preset stores for its type, else the published default."""

    params = dict(_DEFAULTS[curve])
    prefix = CURVE_TYPES[curve] + "."
    for key, value in stored.items():
        if key.startswith(prefix) and isinstance(value, (int, float)) and not isinstance(value, bool):
            member = key[len(prefix):]
            if member in params and math.isfinite(float(value)):
                params[member] = float(value)
    return params


def tonemap(curve: str, x: float, params: Mapping[str, float]) -> float:
    return _FUNCTIONS[curve](x, params)


def curve_points(curve: str, params: Mapping[str, float], *, max_input: float = 8.0,
                 count: int = 128) -> tuple[tuple[float, float], ...]:
    """``(scene value, display value)`` samples for drawing the curve."""

    count = max(2, int(count))
    return tuple((max_input * i / (count - 1), tonemap(curve, max_input * i / (count - 1), params))
                 for i in range(count))


@dataclass(frozen=True, slots=True)
class Grade:
    """The grading values a preset stores, with neutral defaults for the rest."""

    exposure: float = 0.0  # EV, from _exposureCompensation
    slope: tuple[float, float, float] = (1.0, 1.0, 1.0)
    offset: tuple[float, float, float] = (0.0, 0.0, 0.0)
    power: tuple[float, float, float] = (1.0, 1.0, 1.0)
    saturation: float = 1.0
    contrast: float = 1.0
    curve: str = ACES
    params: Mapping[str, float] = field(default_factory=lambda: dict(ACES_DEFAULTS))


def _num(stored: Mapping[str, object], key: str, default: float) -> float:
    value = stored.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        return default
    return float(value)


def grade_from_values(stored: Mapping[str, object], curve: str = ACES) -> Grade:
    """A :class:`Grade` from a preset's ``key -> value`` map (see environment_prefab keys)."""

    pp = "ScenePostProcessing."
    channels = ("Red", "Green", "Blue")
    return Grade(
        exposure=_num(stored, pp + "_exposureCompensation", 0.0),
        slope=tuple(_num(stored, f"{pp}_slope{c}", 1.0) for c in channels),  # type: ignore[arg-type]
        offset=tuple(_num(stored, f"{pp}_offset{c}", 0.0) for c in channels),  # type: ignore[arg-type]
        power=tuple(_num(stored, f"{pp}_power{c}", 1.0) for c in channels),  # type: ignore[arg-type]
        saturation=_num(stored, pp + "_saturation", 1.0),
        contrast=_num(stored, pp + "_contrast", 1.0),
        curve=curve,
        params=curve_parameters(curve, stored),
    )


def srgb_to_linear(value: float) -> float:
    value = _clamp01(value)
    return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4


def linear_to_srgb(value: float) -> float:
    value = _clamp01(value)
    return value * 12.92 if value <= 0.0031308 else 1.055 * value ** (1.0 / 2.4) - 0.055


_LUMA = (0.2126, 0.7152, 0.0722)
_MID_GREY = 0.18


def channel_lut(grade: Grade, channel: int, size: int = 256) -> tuple[float, ...]:
    """Display value for each 8-bit sRGB input, for one channel, before saturation.

    The input is taken as display-referred and expanded to a scene value so
    that a neutral grade on the default curve stays close to the input: the
    point is to compare two settings, not to recover the game's scene light.
    """

    scale = 2.0 ** grade.exposure
    # Map 1.0 display white to the curve input that reaches ~0.98 on the curve.
    white_input = _inverse(grade, 0.98)
    out = []
    for index in range(size):
        linear = srgb_to_linear(index / (size - 1)) * white_input * scale
        linear = max(0.0, linear * grade.slope[channel] + grade.offset[channel]) ** max(1e-3, grade.power[channel])
        if grade.contrast != 1.0:
            linear = _MID_GREY * (max(linear, 0.0) / _MID_GREY) ** max(1e-3, grade.contrast)
        out.append(linear_to_srgb(tonemap(grade.curve, linear, grade.params)))
    return tuple(out)


def _inverse(grade: Grade, target: float) -> float:
    low, high = 0.0, 64.0
    if tonemap(grade.curve, high, grade.params) < target:
        return high
    for _ in range(48):
        middle = (low + high) / 2.0
        if tonemap(grade.curve, middle, grade.params) < target:
            low = middle
        else:
            high = middle
    return max(high, 1e-3)


def apply_saturation(rgb: Sequence[float], saturation: float) -> tuple[float, float, float]:
    luma = sum(weight * value for weight, value in zip(_LUMA, rgb))
    return tuple(_clamp01(luma + (value - luma) * saturation) for value in rgb)  # type: ignore[return-value]


def grade_pixel(grade: Grade, rgb: Sequence[int], luts: Sequence[Sequence[float]] | None = None) -> tuple[int, int, int]:
    """One 8-bit sRGB pixel through the approximate grade (slow; for tests and single samples)."""

    tables = luts or tuple(channel_lut(grade, channel) for channel in range(3))
    graded = tuple(tables[channel][max(0, min(255, int(rgb[channel])))] for channel in range(3))
    graded = apply_saturation(graded, grade.saturation)
    return tuple(int(round(value * 255)) for value in graded)  # type: ignore[return-value]


__all__ = [
    "ACES",
    "ACES_DEFAULTS",
    "CURVES",
    "CURVE_TYPES",
    "GT",
    "GT_DEFAULTS",
    "Grade",
    "HABLE",
    "HABLE_DEFAULTS",
    "aces",
    "apply_saturation",
    "channel_lut",
    "curve_parameters",
    "curve_points",
    "grade_from_values",
    "grade_pixel",
    "gt",
    "hable",
    "linear_to_srgb",
    "srgb_to_linear",
    "tonemap",
]
