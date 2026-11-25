"""The secondary layer of an effect material, as the Visual Effects preview draws it.

Shipped `.pae`/`.paem` materials carry named parameters besides the sprite: noise and
distortion textures, UV scroll speeds, alpha-erosion (dissolve) thresholds and curves,
edge widths and Fresnel exponents. Their names are the only evidence of their meaning,
so this module matches names conservatively and reports every other secondary-looking
parameter as *unmodelled* instead of guessing. The Rust preview approximates the matched
inputs (`EffectParticleMaterial`); it does not run the game's material graph, and a
matched name never proves in-game appearance.

Pure functions only: no Qt, no archive access.
"""

from __future__ import annotations

import math
from typing import Any, Dict, Iterable, Mapping, Optional, Sequence, Tuple

#: Words that make a parameter belong to the secondary layer at all.
SECONDARY_WORDS = ("noise", "distort", "dissolve", "erosion", "fresnel", "scroll", "flow", "uvspeed")
#: Primary sprite inputs, read elsewhere.
PRIMARY_LABELS = frozenset({"_textureEmissive", "_textureBase", "_textureMask"})


def _words(label: str) -> str:
    return str(label or "").lower()


def _finite(value: object) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _pair(value: object) -> Optional[Tuple[float, float]]:
    if isinstance(value, (tuple, list)) and len(value) >= 2:
        first, second = _finite(value[0]), _finite(value[1])
        if first is not None and second is not None:
            return first, second
    return None


def _curve(spline: Mapping[str, Any]) -> Optional[Tuple[float, ...]]:
    samples = spline.get("samples") if isinstance(spline, Mapping) else None
    if not isinstance(samples, (tuple, list)) or not samples:
        return None
    first = samples[0]
    if not isinstance(first, (tuple, list)) or not first:
        return None
    values = tuple(_finite(value) for value in first)
    if any(value is None for value in values):
        return None
    return tuple(min(1.0, max(0.0, float(value))) for value in values)  # type: ignore[arg-type]


def _role(label: str) -> Optional[str]:
    """The secondary input a parameter name identifies, or None."""

    words = _words(label)
    if "dissolve" in words or "erosion" in words:
        if any(token in words for token in ("width", "edge", "hardness")):
            return "dissolve_edge"
        if any(token in words for token in ("ratio", "threshold", "amount", "progress")):
            return "dissolve"
        if "speed" in words:
            return "scroll"
        if "scale" in words or "tiling" in words:
            return "scale"
        return None
    if "fresnel" in words and any(token in words for token in ("power", "exponent", "pow")):
        return "fresnel_power"
    if ("uvspeed" in words or "scrollspeed" in words or "uvscroll" in words
            or ("noise" in words and "speed" in words) or ("flow" in words and "speed" in words)):
        return "scroll"
    if "distort" in words and any(token in words for token in ("intensity", "strength", "amount")):
        return "distortion"
    if "noise" in words and any(token in words for token in ("intensity", "strength", "amount")):
        return "distortion"
    if "noise" in words and any(token in words for token in ("scale", "tiling", "frequency")):
        return "scale"
    return None


def _texture_role(label: str) -> bool:
    words = _words(label)
    return label not in PRIMARY_LABELS and any(token in words for token in ("noise", "distort", "dissolve", "erosion"))


def secondary_layer(material: Mapping[str, Any]) -> Tuple[Dict[str, Any], Tuple[str, ...]]:
    """`(secondary, unmodelled)` for one resolved effect material.

    ``secondary`` holds only the inputs the preview draws: ``texture`` (archive path),
    ``scroll`` (UV per second), ``scale``, ``distortion``, ``dissolve`` (a number or a
    0..1 curve over life), ``dissolve_edge`` and ``fresnel_power``. ``unmodelled`` names
    the secondary-looking parameters that were left out.
    """

    if not isinstance(material, Mapping):
        return {}, ()
    values = material.get("values") if isinstance(material.get("values"), Mapping) else {}
    splines = material.get("splines") if isinstance(material.get("splines"), Mapping) else {}
    textures = material.get("textures") if isinstance(material.get("textures"), Mapping) else {}
    out: Dict[str, Any] = {}
    unmodelled = []
    for label in sorted(values):
        role = _role(label)
        raw = values[label]
        if role == "scroll":
            pair = _pair(raw)
            if pair is not None and "scroll" not in out:
                out["scroll"] = list(pair)
                continue
        elif role is not None:
            number = _finite(raw)
            if number is not None and role not in out:
                out[role] = number
                continue
        if any(word in _words(label) for word in SECONDARY_WORDS):
            unmodelled.append(label)
    for label in sorted(splines):
        role = _role(label)
        curve = _curve(splines[label]) if role == "dissolve" else None
        if curve is not None and "dissolve" not in out:
            out["dissolve"] = list(curve)
        elif any(word in _words(label) for word in SECONDARY_WORDS):
            unmodelled.append(label)
    for label in sorted(textures):
        path = str(textures[label] or "")
        if _texture_role(label) and path and "texture" not in out:
            out["texture"] = path
        elif _texture_role(label) and path:
            unmodelled.append(label)
    if "dissolve" in out and not isinstance(out["dissolve"], list):
        out["dissolve"] = min(1.0, max(0.0, float(out["dissolve"])))
    if "fresnel_power" in out:
        out["fresnel_power"] = min(16.0, max(0.0, float(out["fresnel_power"])))
    if "distortion" in out:
        out["distortion"] = min(1.0, max(-1.0, float(out["distortion"])))
    return out, tuple(dict.fromkeys(unmodelled))


def secondary_note(name: str, secondary: Mapping[str, Any], unmodelled: Sequence[str]) -> str:
    """One status line saying what the preview draws from the secondary layer."""

    drawn = [key for key in ("texture", "scroll", "distortion", "dissolve", "fresnel_power") if key in secondary]
    parts = []
    if drawn:
        parts.append("approximated secondary layer: " + ", ".join(drawn))
    if unmodelled:
        parts.append("not modelled: " + ", ".join(unmodelled[:6]) + (" ..." if len(unmodelled) > 6 else ""))
    return f"{name}: " + "; ".join(parts) + "." if parts else ""


def secondary_textures(emitters: Iterable[Mapping[str, Any]]) -> Tuple[str, ...]:
    """Archive paths of every secondary texture the emitters name, first seen first."""

    seen = []
    for emitter in emitters:
        secondary = emitter.get("secondary") if isinstance(emitter, Mapping) else None
        path = secondary.get("texture") if isinstance(secondary, Mapping) else None
        if path and path not in seen:
            seen.append(str(path))
    return tuple(seen)
