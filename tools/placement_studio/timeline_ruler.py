"""How far apart a timeline's marks stand: as close as their names have room for."""

from __future__ import annotations

from typing import Callable, Sequence

SECOND_STEPS = (0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 15.0, 30.0, 60.0, 120.0, 300.0, 600.0)
FRAME_STEPS = (5, 10, 15, 30, 60, 150, 300, 450, 900, 1800, 3600, 9000, 18000)
#: Free room between the names of two marks.
GAP = 10


def ruler_step(steps: Sequence[float], span: float, end: float, width: float,
               text_width: Callable[[str], int], name: Callable[[float], str]) -> float:
    """The smallest of `steps` whose names stand clear of each other on `width` pixels."""

    per_unit = width / max(span, 1e-6)
    for step in steps:
        # The last marks have the longest names; a half step has more digits than a whole one.
        longest = max(text_width(name(int(end / step) * step - back * step)) for back in range(2))
        if per_unit * step >= longest + GAP:
            return step
    return steps[-1]
