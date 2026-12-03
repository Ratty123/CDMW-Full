"""Visual Effects stage settings: backdrop, emitter light and per-emitter mute.

All of these are viewport-only. They travel to the Rust preview as presentation
display keys and are never written into an exported `.pae`/`.paem`, a draft or a
`.cdmw` package. Pure functions; no Qt.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable, Optional, Sequence, Tuple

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

SURFACE_TARGET_ITEM = 0
SURFACE_TARGET_CHARACTER = 1
SURFACE_TARGET_NONE = 2
SURFACE_TARGET_TEST_SHELL = 3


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
    spawn_guides: bool = False


@dataclass(frozen=True)
class SurfaceSpawnSummary:
    """Preview-only explanation of how surface-spawning emitters sample targets."""

    surface_emitter_count: int = 0
    total_emitter_count: int = 0
    out_of_reach_count: int = 0
    shell_radii: Tuple[float, ...] = ()
    suggest_test_shell: bool = False
    needs_attention: bool = False
    message: str = ""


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
        "effect_show_spawn_guides": bool(stage.spawn_guides),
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
        stage.spawn_guides,
    )


def stage_notice(stage: EffectStage, *, approximated: int = 0) -> str:
    """One line saying what the stage changes and what it does not prove."""

    parts = ["Stage settings are viewport-only and never exported"]
    if stage.emitter_light:
        parts.append("the emitter light is an approximate point light")
    if normalize_motion(stage.motion) != "static":
        parts.append("Stage motion drives world-space trail tests in the viewport only")
    if stage.spawn_guides:
        parts.append("spawn shell guides are viewport-only")
    if stage.muted:
        parts.append(f"{len(stage.muted)} emitter(s) hidden in the preview only")
    if approximated:
        parts.append(f"{approximated} emitter(s) use an approximated secondary layer")
    return "; ".join(parts) + ". Verify the effect in game."


def _spawn_radii(spawn_volume_data: Sequence[float]) -> Tuple[float, float, float]:
    """Return ``(normal_offset, outer_radius, inner_radius)`` from volume data."""

    values = tuple(float(v) for v in (spawn_volume_data or ()))
    offset = values[0] if len(values) > 0 and math.isfinite(values[0]) else 0.0
    outer = max(0.0, values[2]) if len(values) > 2 and math.isfinite(values[2]) else 0.0
    inner = max(0.0, values[3]) if len(values) > 3 and math.isfinite(values[3]) else 0.0
    return offset, outer, inner


def test_shell_radius_for(spawn_volume_type: int, spawn_volume_data: Sequence[float]) -> Optional[float]:
    """Radius for the preview-only synthetic test shell, matching the Rust preview helper."""

    kind = int(spawn_volume_type)
    if kind == 5:
        return 0.5
    if kind != 6:
        return None
    _offset, outer, inner = _spawn_radii(spawn_volume_data)
    if outer > 0.0 and outer + 1e-5 < inner:
        return None
    if outer > 0.0:
        bary_floor = min(outer, inner / 0.96) if inner > 0.0 else 0.0
        return max(0.5 * (inner + outer), bary_floor, min(0.05, outer))
    return max(0.5, inner / 0.96 + 0.5)


def describe_emitter_surface_spawn(
    spawn_volume_type: int,
    spawn_volume_data: Sequence[float],
    spawn_mesh: str = "",
) -> str:
    """Short explanation of how a single emitter's surface-spawning parameters behave."""

    kind = int(spawn_volume_type)
    if kind == 5:
        clean_mesh = str(spawn_mesh or "").strip()
        if clean_mesh:
            basename = clean_mesh.rsplit("/", 1)[-1]
            return f"Surface spawn (type 5): spawns on authored mesh {basename}."
        return "Surface spawn (type 5): uses the selected preview surface (Item, Character, or Test Shell)."
    if kind != 6:
        return ""
    offset, outer, inner = _spawn_radii(spawn_volume_data)
    if outer > 0.0 and outer + 1e-5 < inner:
        band = f"empty shell (inner {inner:.2f} m > outer {outer:.2f} m)"
    elif inner > 0.0 and outer > 0.0:
        band = f"target triangles between {inner:.2f}–{outer:.2f} m from anchor"
    elif inner > 0.0:
        band = f"target triangles beyond {inner:.2f} m from anchor"
    elif outer > 0.0:
        band = f"target triangles within {outer:.2f} m of anchor"
    else:
        band = "full target surface"
    if abs(offset) > 1e-4:
        return f"Surface spawn (type 6): samples {band} ({offset:+.2f} m normal offset)."
    return f"Surface spawn (type 6): samples {band}."


def max_surface_distance_from_anchor(
    bounds: Optional[Tuple[Tuple[float, float, float], Tuple[float, float, float]]],
    anchor_scene: Sequence[float] = (0.0, 0.0, 0.0),
    scale: float = 1.0,
) -> Optional[float]:
    """Approximate furthest vertex distance from the effect anchor in local effect space."""

    if bounds is None:
        return None
    low, high = bounds
    if len(low) < 3 or len(high) < 3:
        return None
    ax = float(anchor_scene[0]) if len(anchor_scene) > 0 else 0.0
    ay = float(anchor_scene[1]) if len(anchor_scene) > 1 else 0.0
    az = float(anchor_scene[2]) if len(anchor_scene) > 2 else 0.0
    denom = max(abs(float(scale)), 1e-4)
    furthest = 0.0
    for x in (float(low[0]), float(high[0])):
        for y in (float(low[1]), float(high[1])):
            for z in (float(low[2]), float(high[2])):
                dist = math.sqrt((x - ax) ** 2 + (y - ay) ** 2 + (z - az) ** 2) / denom
                if dist > furthest:
                    furthest = dist
    return furthest


def _emitter_attr(emitter: object, name: str, default: object) -> object:
    if isinstance(emitter, dict):
        return emitter.get(name, default)
    return getattr(emitter, name, default)


def surface_spawn_summary(
    emitters: Iterable[object],
    *,
    surface_target: int,
    surface_max_radius: Optional[float] = None,
    has_item_surface: bool = True,
    has_character_surface: bool = False,
    show_character: bool = True,
) -> SurfaceSpawnSummary:
    """Summarize surface-spawning compatibility for the active viewport Surface target."""

    emitter_list = tuple(emitters or ())
    total = len(emitter_list)
    surface_emitters = []
    for emitter in emitter_list:
        kind = int(_emitter_attr(emitter, "spawn_volume_type", 0) or 0)
        if kind == 6:
            surface_emitters.append(emitter)
        elif kind == 5:
            has_authored = bool(
                str(_emitter_attr(emitter, "spawn_mesh", "") or "").strip()
                or _emitter_attr(emitter, "spawn_surface", None)
            )
            if not has_authored:
                surface_emitters.append(emitter)
    if not surface_emitters:
        return SurfaceSpawnSummary(total_emitter_count=total)

    radii = []
    out_of_reach = 0
    for emitter in surface_emitters:
        kind = int(_emitter_attr(emitter, "spawn_volume_type", 0) or 0)
        data = _emitter_attr(emitter, "spawn_volume_data", (0.0, 0.0, 0.0, 0.0))
        r = test_shell_radius_for(kind, data)  # type: ignore[arg-type]
        if r is not None and r not in radii:
            radii.append(r)
        if kind == 6:
            _offset, outer, inner = _spawn_radii(data)  # type: ignore[arg-type]
            if outer > 0.0 and outer + 1e-5 < inner:
                out_of_reach += 1
            elif (
                surface_target in (SURFACE_TARGET_ITEM, SURFACE_TARGET_CHARACTER)
                and surface_max_radius is not None
                and inner > surface_max_radius + 1e-3
            ):
                out_of_reach += 1

    count = len(surface_emitters)
    shell_radii = tuple(radii)
    suggest_test_shell = False
    needs_attention = False

    if surface_target == SURFACE_TARGET_NONE:
        message = (
            f"{count} surface-spawning emitter(s) produce no particles while Surface: None is active. "
            "Choose Item, Character, or Test Shell to preview them (preview only)."
        )
        suggest_test_shell = True
        needs_attention = True
    elif surface_target == SURFACE_TARGET_CHARACTER and not has_character_surface:
        message = (
            f"{count} surface-spawning emitter(s) need a surface mesh, but no game character surface is loaded. "
            "Switch Surface to Item or Test Shell (preview only)."
        )
        suggest_test_shell = True
        needs_attention = True
    elif surface_target == SURFACE_TARGET_ITEM and not has_item_surface:
        message = (
            f"{count} surface-spawning emitter(s) need a surface mesh, but no item surface is available. "
            "Switch Surface to Character or Test Shell (preview only)."
        )
        suggest_test_shell = True
        needs_attention = True
    elif surface_target == SURFACE_TARGET_TEST_SHELL:
        radii_text = ", ".join(f"{r:.2f} m" for r in shell_radii) or "target radii"
        message = (
            f"Surface: Test Shell active ({radii_text}) for {count} surface emitter(s). "
            "Synthetic preview stand-in only; never exported and does not verify game target binding."
        )
    else:
        surface_name = "Character" if surface_target == SURFACE_TARGET_CHARACTER else "Item"
        char_note = (
            " (enable Character in Preview options to see the character mesh)"
            if surface_target == SURFACE_TARGET_CHARACTER and not show_character
            else ""
        )
        if out_of_reach > 0:
            reach_text = f" (~{surface_max_radius:.2f} m reach)" if surface_max_radius is not None else ""
            fitting = count - out_of_reach
            fit_note = f" ({fitting} closer emitter(s) still sample it)" if fitting > 0 else ""
            message = (
                f"{out_of_reach} of {count} surface emitter(s) require a radius beyond the {surface_name} surface"
                f"{reach_text}{fit_note}. Use Test Shell or Spawn shells to inspect all bands (preview only){char_note}."
            )
            suggest_test_shell = True
            needs_attention = True
        else:
            message = (
                f"{count} emitter(s) sample the {surface_name} surface (preview only). "
                f"Toggle Spawn shells to inspect inner/outer radius bands{char_note}."
            )

    return SurfaceSpawnSummary(
        surface_emitter_count=count,
        total_emitter_count=total,
        out_of_reach_count=out_of_reach,
        shell_radii=shell_radii,
        suggest_test_shell=suggest_test_shell,
        needs_attention=needs_attention,
        message=message,
    )


__all__ = [
    "BACKDROPS",
    "BLOOM_STRENGTH_RANGE",
    "EffectStage",
    "MOTIONS",
    "SURFACE_TARGET_CHARACTER",
    "SURFACE_TARGET_ITEM",
    "SURFACE_TARGET_NONE",
    "SURFACE_TARGET_TEST_SHELL",
    "SurfaceSpawnSummary",
    "describe_emitter_surface_spawn",
    "max_surface_distance_from_anchor",
    "normalize_backdrop",
    "normalize_motion",
    "normalize_muted",
    "stage_display_patch",
    "stage_notice",
    "surface_spawn_summary",
    "test_shell_radius_for",
    "toggle_muted",
]
