"""Step 3 Appearance and Dyes rules: finish presets, dye target validation, the
viewport-only test dye state and glow feedback. Pure; no Qt.

Test dyes and the mask channel highlight are presentation only. They travel to the
Rust preview as display keys and are never part of the draft, a package or a DDS.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable, Optional, Sequence, Tuple

from cdmw.domain.new_item.surface import SurfaceEdit

#: id -> (label, sRGB colour, roughness, metallic). Starting points for a part's
#: surface; the game shader's response still decides the final look.
FINISH_PRESETS = {
    "brushed_steel": ("Brushed Steel", (0.62, 0.63, 0.65), 0.35, 1.0),
    "burnished_gold": ("Burnished Gold", (1.0, 0.77, 0.34), 0.25, 1.0),
    "matte_leather": ("Matte Leather", (0.36, 0.24, 0.16), 0.75, 0.0),
    "woven_cloth": ("Woven Cloth", (0.55, 0.52, 0.47), 0.9, 0.0),
    "dark_obsidian": ("Dark Obsidian", (0.05, 0.05, 0.07), 0.12, 0.0),
    "glowing_rune": ("Glowing Rune", (0.2, 0.6, 1.0), 0.4, 0.0),
}


def finish_edit(preset: str) -> SurfaceEdit:
    try:
        _label, colour, roughness, metallic = FINISH_PRESETS[preset]
    except KeyError as error:
        raise ValueError(f"Unknown material finish: {preset}.") from error
    edit = SurfaceEdit(colour, roughness, metallic)
    edit.validate()
    return edit


def dye_target_status(name: str, exported: Sequence[str]) -> Tuple[bool, str]:
    """Whether ``name`` is exactly one of the exported submesh names (exact_pac safety)."""

    name = str(name or "").strip()
    if not name:
        return False, "Choose the exported submesh this dye applies to."
    if name in exported:
        return True, f"✓ Matches exported submesh “{name}”."
    folded = [candidate for candidate in exported if candidate.casefold() == name.casefold()]
    hint = f" Did you mean “{folded[0]}”? Names must match exactly." if folded else ""
    return False, f"✗ No exported submesh is named “{name}”.{hint}"


HIGHLIGHTS: Tuple[Tuple[int, str], ...] = (
    (0, "Off"), (1, "R / G / B regions"), (2, "Red channel (slot 0)"),
    (3, "Green channel (slot 1)"), (4, "Blue channel (slot 2)"),
)


@dataclass(frozen=True)
class DyeTestState:
    """The viewport's test dye: a swatch per mask channel and the highlight mode."""

    enabled: bool = False
    swatches: Tuple[Optional[Tuple[float, float, float]], ...] = (None, None, None)
    highlight: int = 0


def _swatch(value) -> Optional[Tuple[float, float, float]]:
    if value is None:
        return None
    values = tuple(float(channel) for channel in value)
    if len(values) != 3 or not all(math.isfinite(channel) for channel in values):
        raise ValueError("A test dye swatch needs three finite RGB channels.")
    return tuple(min(1.0, max(0.0, channel)) for channel in values)  # type: ignore[return-value]


def dye_display_patch(state: DyeTestState) -> dict:
    """The presentation display keys the Rust preview reads (viewport only)."""

    swatches = list(state.swatches) + [None] * (3 - len(state.swatches))
    return {
        "dye_mask_highlight": int(min(4, max(0, int(state.highlight)))),
        "dye_test_swatches": [list(_swatch(value)) if state.enabled and value is not None else None
                              for value in swatches[:3]],
    }


#: Shown when no game palette is available (no game folder, or the table is unread):
#: a small hand-picked set, labelled as such, never presented as the game's palette.
CURATED_DYE_SWATCHES: Tuple[Tuple[str, Tuple[float, float, float]], ...] = (
    ("Crimson", (0.62, 0.08, 0.10)), ("Rust", (0.55, 0.25, 0.12)), ("Ochre", (0.80, 0.60, 0.20)),
    ("Gold", (0.86, 0.70, 0.30)), ("Forest", (0.16, 0.36, 0.18)), ("Teal", (0.10, 0.45, 0.45)),
    ("Royal blue", (0.16, 0.25, 0.62)), ("Violet", (0.42, 0.22, 0.55)), ("Ivory", (0.92, 0.89, 0.80)),
    ("Ash", (0.62, 0.62, 0.62)), ("Iron", (0.30, 0.31, 0.33)), ("Black", (0.05, 0.05, 0.06)),
)
CURATED_GROUP_LABEL = "Curated swatches (not from the game)"


def dye_color_groups(index) -> Tuple[Tuple[str, Tuple[Tuple[float, float, float], ...]], ...]:
    """``(label, swatches)`` per palette: the game's DyeColorGroupInfo groups from a
    loaded dye index (``color_groups``), then the curated fallback, which is always there."""

    out = []
    for entry in getattr(index, "color_groups", None) or ():
        label = str(getattr(entry, "name", "") or getattr(entry, "label", "") or "")
        swatches = []
        for colour in getattr(entry, "colors", None) or ():
            try:
                rgb = _swatch(colour)
            except (TypeError, ValueError):
                continue
            if rgb is not None:
                swatches.append(rgb)
        if swatches:
            label = label or f"Dye group {len(out) + 1}"
            if getattr(entry, "blocked", False):
                label += " (locked in game)"
            out.append((label, tuple(swatches)))
    out.append((CURATED_GROUP_LABEL, tuple(rgb for _name, rgb in CURATED_DYE_SWATCHES)))
    return tuple(out)


GLOW_STRENGTH_MAX_GAME = 20.0


def glow_percent_to_intensity(percent: float) -> float:
    """Map perceptual 0–100% glow strength to game intensity 0.0–20.0."""

    value = float(percent)
    if not math.isfinite(value):
        return 0.0
    pct = min(100.0, max(0.0, value))
    return round(GLOW_STRENGTH_MAX_GAME * (pct / 100.0) ** 2, 3)


def glow_intensity_to_percent(intensity: float) -> int:
    """Map game glow intensity 0.0–20.0 back to a 0–100% perceptual slider step."""

    value = float(intensity)
    if not math.isfinite(value) or value <= 0.0:
        return 0
    clamped = min(GLOW_STRENGTH_MAX_GAME, value)
    return int(round(100.0 * math.sqrt(clamped / GLOW_STRENGTH_MAX_GAME)))


def glow_feedback(intensity: float, pulse_frequency: float = 0.0) -> str:
    """What the HDR preview does with this glow: subtle up to 0.5, HDR bloom halo above 0.5."""

    intensity = float(intensity)
    if not math.isfinite(intensity) or intensity <= 0.0:
        return "No glow (0% · 0.00): the part does not emit light."
    percent = glow_intensity_to_percent(intensity)
    halo = "a visible HDR bloom halo spreads beyond the part" if intensity > 0.5 else "subtle glow without a bloom halo"
    pulse = f"; pulses {pulse_frequency:g} time(s) a second" if pulse_frequency > 0 else ""
    return f"Strength {percent}% ({intensity:.2f}): {halo}{pulse}. Viewport preview; verify the glow in game."


@dataclass(frozen=True)
class TextureStripRow:
    part: str
    role: str
    path: str
    status: str
    conversion: str = ""


ROLE_LABELS = {"base_color": "Base Color", "basecolor": "Base Color", "albedo": "Base Color", "normal": "Normal",
               "material": "Material", "emissive": "Emissive", "mask": "Mask", "layer_mask": "Mask"}


def texture_strip_rows(slots: Iterable[object]) -> Tuple[TextureStripRow, ...]:
    """Per-part texture map rows from an imported material manifest's slots."""

    rows = []
    for slot in slots or ():
        semantic = str(getattr(slot, "semantic", "") or "").casefold()
        rows.append(TextureStripRow(
            part=str(getattr(slot, "target_material", "") or ""),
            role=ROLE_LABELS.get(semantic, semantic.replace("_", " ").title() or "Texture"),
            path=str(getattr(slot, "source_path", "") or getattr(slot, "target_path", "") or ""),
            status=str(getattr(getattr(slot, "status", ""), "value", getattr(slot, "status", "")) or ""),
            conversion=str(getattr(slot, "conversion", "") or ""),
        ))
    return tuple(sorted(rows, key=lambda row: (row.part.casefold(), row.role)))


__all__ = [
    "CURATED_DYE_SWATCHES",
    "CURATED_GROUP_LABEL",
    "DyeTestState",
    "FINISH_PRESETS",
    "GLOW_STRENGTH_MAX_GAME",
    "HIGHLIGHTS",
    "TextureStripRow",
    "dye_color_groups",
    "dye_display_patch",
    "dye_target_status",
    "finish_edit",
    "glow_feedback",
    "glow_intensity_to_percent",
    "glow_percent_to_intensity",
    "texture_strip_rows",
]
