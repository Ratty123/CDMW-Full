"""Visual Effects stage settings: backdrop, emitter light and per-emitter mute.

All of these are viewport-only. They travel to the Rust preview as presentation
display keys and are never written into an exported `.pae`/`.paem`, a draft or a
`.cdmw` package. Pure functions; no Qt.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable, Optional, Tuple

#: (id, label) in the order the stage offers them. Studio keeps the viewport's colour.
BACKDROPS: Tuple[Tuple[str, str], ...] = (
    ("studio", "Studio"),
    ("dark_arena", "Dark Arena"),
    ("dusk", "Dusk"),
    ("night_torch", "Night Torch"),
)
BACKDROP_IDS = frozenset(identifier for identifier, _label in BACKDROPS)
MOTIONS: Tuple[Tuple[str, str], ...] = (
    ("static", "Static"),
    ("idle_sway", "Idle sway"),
    ("weapon_swing", "Weapon swing"),
    ("orbit_path", "Orbit path"),
)
MOTION_IDS = frozenset(identifier for identifier, _label in MOTIONS)
#: Emitter indices the stage can address (the helper's Solo control has the same bound).
MAX_EMITTER_INDEX = 127
MAX_LAYER_INDEX = 15
LIGHT_INTENSITY_RANGE = (0.0, 16.0)
BLOOM_STRENGTH_RANGE = (0.0, 2.0)


@dataclass(frozen=True)
class EffectStage:
    """What the stage shows. ``muted`` holds ``(layer, emitter)`` pairs."""

    backdrop: str = "studio"
    emitter_light: bool = False
    light_intensity: float = 1.5
    muted: Tuple[Tuple[int, int], ...] = field(default_factory=tuple)
    bloom_strength: float = 0.75
    motion: str = "static"
    ground: Optional[bool] = None


def normalize_backdrop(value: object) -> str:
    text = str(value or "").strip().casefold().replace(" ", "_").replace("-", "_")
    return text if text in BACKDROP_IDS else "studio"


def normalize_motion(value: object) -> str:
    text = str(value or "").strip().casefold().replace(" ", "_").replace("-", "_")
    return text if text in MOTION_IDS else "static"


def normalize_muted(pairs: Iterable[object]) -> Tuple[Tuple[int, int], ...]:
    """Valid, de-duplicated ``(layer, emitter)`` pairs in first-seen order."""

    seen = []
    for pair in pairs or ():
        if not isinstance(pair, (tuple, list)) or len(pair) != 2:
            continue
        try:
            layer, emitter = int(pair[0]), int(pair[1])
        except (TypeError, ValueError):
            continue
        if 0 <= layer <= MAX_LAYER_INDEX and 0 <= emitter <= MAX_EMITTER_INDEX and (layer, emitter) not in seen:
            seen.append((layer, emitter))
    return tuple(seen)


def stage_display_patch(stage: EffectStage) -> dict:
    """The presentation ``display`` keys the Rust preview reads for this stage."""

    intensity = float(stage.light_intensity)
    if not math.isfinite(intensity):
        raise ValueError("Emitter light intensity must be a finite number.")
    bloom = float(stage.bloom_strength)
    if not math.isfinite(bloom):
        raise ValueError("Bloom glow strength must be a finite number.")
    low, high = LIGHT_INTENSITY_RANGE
    b_low, b_high = BLOOM_STRENGTH_RANGE
    patch = {
        "effect_backdrop": normalize_backdrop(stage.backdrop),
        "effect_emitter_light": {
            "enabled": bool(stage.emitter_light),
            "intensity": min(high, max(low, intensity)),
        },
        "effect_muted_emitters": [list(pair) for pair in normalize_muted(stage.muted)],
        "effect_bloom_strength": min(b_high, max(b_low, bloom)),
        "effect_motion": normalize_motion(stage.motion),
    }
    if stage.ground is not None:
        patch["effect_ground_visible"] = bool(stage.ground)
    return patch


def toggle_muted(stage: EffectStage, layer: int, emitter: int, muted: bool) -> EffectStage:
    pairs = [pair for pair in normalize_muted(stage.muted) if pair != (int(layer), int(emitter))]
    if muted:
        pairs.append((int(layer), int(emitter)))
    return EffectStage(
        stage.backdrop,
        stage.emitter_light,
        stage.light_intensity,
        normalize_muted(pairs),
        stage.bloom_strength,
        normalize_motion(stage.motion),
        stage.ground,
    )


def stage_notice(stage: EffectStage, *, approximated: int = 0) -> str:
    """One line saying what the stage changes and what it does not prove."""

    parts = ["Stage settings are viewport-only and never exported"]
    if stage.emitter_light:
        parts.append("the emitter light is an approximate point light")
    if normalize_motion(stage.motion) != "static":
        parts.append("Stage motion drives world-space trail tests in the viewport only")
    if stage.muted:
        parts.append(f"{len(stage.muted)} emitter(s) hidden in the preview only")
    if approximated:
        parts.append(f"{approximated} emitter(s) use an approximated secondary layer")
    return "; ".join(parts) + ". Verify the effect in game."


def live_edit_layer_args(stem: str) -> Optional[dict]:
    """``effect_apply`` arguments for Live Link, or None without a stem."""

    from cdmw.domain.live_link.promotion import _layer_id

    stem = str(stem or "").strip()
    if not stem:
        return None
    return {"stem": stem, "layer_id": _layer_id({"stem": stem})}


__all__ = [
    "BACKDROPS",
    "BLOOM_STRENGTH_RANGE",
    "EffectStage",
    "MOTIONS",
    "live_edit_layer_args",
    "normalize_backdrop",
    "normalize_motion",
    "normalize_muted",
    "stage_display_patch",
    "stage_notice",
    "toggle_muted",
]
