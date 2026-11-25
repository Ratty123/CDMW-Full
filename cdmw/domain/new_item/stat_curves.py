"""Enhancement-ladder and bonus-level curve tools for Step 4. Pure; no Qt.

Values are raw stored game numbers, so every result is an integer bounded by the
caller's range. A curve runs from the column's first level to its last; the levels
between are rewritten. "Scale" multiplies every level by one factor instead.
None of this claims a balanced or in-game-verified result.
"""

from __future__ import annotations

import math
from typing import Optional, Sequence, Tuple

#: (id, label) for the Ladder curve chooser.
CURVE_MODES: Tuple[Tuple[str, str], ...] = (
    ("linear", "Linear"),
    ("smooth", "Smooth ease"),
    ("exponential", "Exponential"),
    ("scale", "× Factor"),
)
CURVE_IDS = frozenset(identifier for identifier, _label in CURVE_MODES)
INT64_RANGE = (-(1 << 63), (1 << 63) - 1)


def _bounded(value: float, minimum: int, maximum: int) -> int:
    if not math.isfinite(value):
        raise ValueError("The curve produced a value that is not finite.")
    return int(min(maximum, max(minimum, round(value))))


def curve_weight(mode: str, t: float) -> float:
    """0..1 progress along the curve for ``t`` in 0..1."""

    t = min(1.0, max(0.0, float(t)))
    if mode == "smooth":
        return t * t * (3.0 - 2.0 * t)
    if mode == "exponential":
        return (math.exp(3.0 * t) - 1.0) / (math.exp(3.0) - 1.0)
    return t


def ladder_curve(first: int, last: int, levels: int, mode: str, *,
                 minimum: int = INT64_RANGE[0], maximum: int = INT64_RANGE[1]) -> Tuple[int, ...]:
    """``levels`` values from ``first`` to ``last`` along ``mode`` (not "scale")."""

    if mode not in CURVE_IDS or mode == "scale":
        raise ValueError(f"Unknown ladder curve: {mode}.")
    if levels <= 0:
        return ()
    if levels == 1:
        return (_bounded(first, minimum, maximum),)
    span = float(last) - float(first)
    return tuple(_bounded(float(first) + span * curve_weight(mode, index / (levels - 1)), minimum, maximum)
                 for index in range(levels))


def scale_values(values: Sequence[Optional[int]], factor: float, *,
                 minimum: int = INT64_RANGE[0], maximum: int = INT64_RANGE[1]) -> Tuple[Optional[int], ...]:
    """Every present value times ``factor``; absent (None) values stay absent."""

    factor = float(factor)
    if not math.isfinite(factor):
        raise ValueError("The scale factor must be a finite number.")
    return tuple(None if value is None else _bounded(float(value) * factor, minimum, maximum) for value in values)


def apply_curve(values: Sequence[Optional[int]], mode: str, factor: float = 1.0, *,
                minimum: int = INT64_RANGE[0], maximum: int = INT64_RANGE[1]) -> Tuple[Optional[int], ...]:
    """The column after one curve tool. A curve needs a first and a last value."""

    if mode == "scale":
        return scale_values(values, factor, minimum=minimum, maximum=maximum)
    present = [index for index, value in enumerate(values) if value is not None]
    if len(present) < 2:
        raise ValueError("A curve needs values at the first and last level.")
    first, last = values[present[0]], values[present[-1]]
    curve = ladder_curve(int(first), int(last), len(values), mode, minimum=minimum, maximum=maximum)
    return tuple(curve)


def bonus_curve(first: int, last: int, levels: int, mode: str, minimum: int, maximum: int) -> Tuple[int, ...]:
    """Per-enhancement-level bonus parameters within the definition's shipped range."""

    if minimum > maximum:
        raise ValueError("The bonus range is empty.")
    return ladder_curve(first, last, levels, "linear" if mode == "scale" else mode, minimum=minimum, maximum=maximum)


def range_hint(minimum: int, maximum: int, *, label: str = "Shipped range") -> str:
    return f"{label}: {minimum:,} to {maximum:,}"


__all__ = ["CURVE_MODES", "apply_curve", "bonus_curve", "curve_weight", "ladder_curve", "range_hint", "scale_values"]
