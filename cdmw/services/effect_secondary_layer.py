"""The secondary layer of an effect material, as the Visual Effects preview draws it.

Shipped `.pae`/`.paem` materials carry named parameters besides the sprite: noise and
distortion textures, UV scroll speeds, alpha-erosion (dissolve) thresholds and curves,
edge widths and Fresnel exponents. Their names are the only evidence of their meaning,
so this module matches names conservatively and reports every other secondary-looking
parameter as *unmodelled* instead of guessing.

The names the game actually ships come first (`SHIPPED_NAMES`; surveyed over all 560
shipped `.paem` emitters on 2026-11-25): the uber materials erode with `_alphaTest`
times `_alphaTestSpline` over life (the sprite's own coverage, not a noise field),
fade by `_fresnelAlpha` times `_fresnelAlphaSpline`, warp the sprite by
`_textureDistortion` at `_selfDistortionIntensity`, and colour through the
`_temperatureColorSpline` ramp (already drawn as the colour over life). The generic
words (`dissolve`, `noise`, `fresnel` with `power` ...) remain for authored materials. The Rust preview approximates the matched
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
        if any(token in words for token in ("ratio", "threshold", "progress")):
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
    if "distort" in words and "scene" not in words and any(
            token in words for token in ("intensity", "strength", "amount")):
        return "distortion"
    if "noise" in words and any(token in words for token in ("intensity", "strength", "amount")):
        return "distortion"
    if "noise" in words and any(token in words for token in ("scale", "tiling", "frequency")):
        return "scale"
    return None


#: A constant alpha test at or below this is a plain cutout (shipped values sit at
#: 0.001 to 0.004), not a dissolve.
ALPHA_TEST_MIN = 0.02
#: The coverage cut of the shipped alpha test is hard; this is only its anti-aliasing.
ALPHA_TEST_EDGE = 0.02
#: Shipped names read by `_shipped_layer`; the generic matcher never sees them.
SHIPPED_NAMES = frozenset({
    "_alphaTest", "_alphaTestSpline", "_fresnelAlpha", "_fresnelAlphaSpline",
    "_selfDistortionIntensity", "_selfDistortionIntensitySpline", "_sceneDistortionIntensity",
    "_sceneDistortionIntensitySpline", "_textureDissolveMaskScale", "_temperatureColorSpline",
    "_textureMaskOffset", "_textureMaskOffsetSpline", "_textureMaskScale",
    "_dissolveAmount", "_dissolveAmountSpline",
    "_noisePanning_x", "_noisePanning_y", "_noisePanning_xSpline", "_noisePanning_ySpline",
    "_useFresnelEmissive", "_fresnelEmissiveIntensity", "_fresnelEmissiveRate",
    "_emissiveIntensityExponent", "_depthBiasAlpha",
    "_textureOpticalFlow", "_opticalFlowStrength", "_opticalFlowStrengthSpline",
    "_depthOffsetTexture", "_depthOffset", "_useDepthOffsetTexture", "_depthOffsetCurvature",
})


def _raw_curve(spline: object) -> Optional[Tuple[float, ...]]:
    """The first component's samples, unclamped (a multiplier over life), or None."""

    samples = spline.get("samples") if isinstance(spline, Mapping) else None
    if not isinstance(samples, (tuple, list)) or not samples:
        return None
    first = samples[0]
    if not isinstance(first, (tuple, list)) or not first:
        return None
    values = tuple(_finite(value) for value in first)
    return None if any(value is None for value in values) else values  # type: ignore[return-value]


def _over_life(base: float, spline: object, low: float, high: float):
    """``base`` times its spline over life, multiplied before clamping: a number when
    constant, else a list (shipped alpha-test splines reach 4.9)."""

    curve = _raw_curve(spline)
    values = [min(high, max(low, base * sample)) for sample in (curve or (1.0,))]
    if max(values) - min(values) <= 1e-4:
        return values[0]
    return values


def _shipped_layer(values: Mapping[str, Any], splines: Mapping[str, Any], textures: Mapping[str, Any],
                   out: Dict[str, Any], unmodelled: list, *, material_name: str = "") -> None:
    """Read the parameter names the shipped uber materials use."""

    mat_flags = _finite(values.get("_materialFlags"))
    flags_int = int(mat_flags) if mat_flags is not None else None
    lowered_mat = material_name.lower()

    alpha_test = _finite(values.get("_alphaTest"))
    if alpha_test is not None:
        raw_curve = _raw_curve(splines.get("_alphaTestSpline"))
        if raw_curve:
            raw_products = [alpha_test * sample for sample in raw_curve]
            peak_raw = max(raw_products)
            if peak_raw > 1.05:
                # Authored alpha-test ramps can peak up to 5.0 alongside _alphaTest=1.0;
                # normalize by peak_raw so dissolve animates instead of saturating at 1.0.
                values_list = [min(1.0, max(0.0, value / peak_raw)) for value in raw_products]
            else:
                values_list = [min(1.0, max(0.0, value)) for value in raw_products]
        else:
            values_list = [min(1.0, max(0.0, alpha_test))]
        if all(value >= 0.99 for value in values_list):
            values_list = [min(0.95, value) for value in values_list]
        dissolve = values_list[0] if max(values_list) - min(values_list) <= 1e-4 else values_list
        peak = max(dissolve) if isinstance(dissolve, list) else dissolve
        if peak > ALPHA_TEST_MIN:
            out["dissolve"] = dissolve
            out["dissolve_source"] = "alpha_test"
            out["dissolve_edge"] = ALPHA_TEST_EDGE
    dissolve_amt = _finite(values.get("_dissolveAmount"))
    if "dissolve" not in out and dissolve_amt is not None and (dissolve_amt > 0.0 or "_dissolveAmountSpline" in splines):
        dissolve = _over_life(max(0.0, dissolve_amt), splines.get("_dissolveAmountSpline"), 0.0, 1.0)
        peak = max(dissolve) if isinstance(dissolve, list) else dissolve
        if peak > 0.0 and ("_textureDissolve" in textures or "_textureDissolveMask" in textures or "_textureNoise" in textures):
            out["dissolve"] = dissolve
            out["dissolve_source"] = "dissolve_amount"
            out["dissolve_edge"] = 0.05
    fresnel = _finite(values.get("_fresnelAlpha"))
    if fresnel is not None and abs(fresnel) > 0.0:
        out["fresnel_power"] = _over_life(fresnel, splines.get("_fresnelAlphaSpline"), -16.0, 16.0)
    distortion = _finite(values.get("_selfDistortionIntensity"))
    if distortion is not None and (distortion != 0.0 or "_selfDistortionIntensitySpline" in splines) and "_textureDistortion" in textures:
        # Without its texture the warp has no source; procedural noise would invent one.
        out["distortion"] = _over_life(distortion, splines.get("_selfDistortionIntensitySpline"), -1.0, 1.0)
    scene = _finite(values.get("_sceneDistortionIntensity"))
    if scene is not None and (abs(scene) > 1e-4 or "_sceneDistortionIntensitySpline" in splines) and "_textureDistortion" in textures:
        sp_samples = _raw_curve(splines.get("_sceneDistortionIntensitySpline"))
        non_const_spline = bool(sp_samples) and (max(sp_samples) - min(sp_samples) > 1e-4)
        # LightMap smoke serializes unused distortion constants; standard emissive materials ship a 0.1 default
        # unless a non-constant spline or EffectDistortion material drives real heat shimmer.
        default_emissive_noise = (
            "distortion" not in lowered_mat
            and "_textureEmissive" in textures
            and abs(scene - 0.1) <= 1e-4
            and not non_const_spline
        )
        if "lightmap" not in lowered_mat and not default_emissive_noise:
            out["scene_distortion"] = _over_life(scene, splines.get("_sceneDistortionIntensitySpline"), 0.0, 4.0)
    if "_textureDissolveMask" in textures:
        scale = _pair(values.get("_textureDissolveMaskScale"))
        if scale is not None:
            out["scale"] = (scale[0] + scale[1]) / 2.0
    ramp = splines.get("_temperatureColorSpline")
    samples = ramp.get("samples") if isinstance(ramp, Mapping) else None
    if any(samples or ()):
        out["ramp"] = "_temperatureColorSpline"
    offset = _pair(values.get("_textureMaskOffset"))
    mask_scale = _pair(values.get("_textureMaskScale"))
    if offset is not None or "_textureMaskOffsetSpline" in splines:
        ox, oy = offset or (0.0, 0.0)
        if ox != 0.0 or oy != 0.0 or "_textureMaskOffsetSpline" in splines:
            out["mask_offset"] = [ox, oy]
    if mask_scale is not None:
        out["mask_scale"] = [mask_scale[0], mask_scale[1]]
    pan = (_finite(values.get("_noisePanning_x")), _finite(values.get("_noisePanning_y")))
    if None not in pan and pan != (0.0, 0.0):
        out["scroll"] = [pan[0], pan[1]]
    if values.get("_useFresnelEmissive"):
        fresnel_emissive = _finite(values.get("_fresnelEmissiveIntensity"))
        out["fresnel_emissive"] = max(0.0, fresnel_emissive if fresnel_emissive is not None else 1.0)
    emissive_exp = _finite(values.get("_emissiveIntensityExponent"))
    if emissive_exp is not None and emissive_exp > 0.0 and abs(emissive_exp - 1.0) > 1e-4:
        # DXIL `c424fdfd_ps` only applies `_emissiveIntensityExponent` to RGB when `_materialFlags & 0x200`
        # (or in lightning shaders); unflagged fire/ember assets serialize default 5.0 while bypassing pow().
        if "lightning" in lowered_mat or (flags_int is not None and (flags_int & 0x200) != 0):
            out["emissive_exponent"] = emissive_exp
    depth_bias = _finite(values.get("_depthBiasAlpha"))
    if depth_bias is not None and depth_bias > 0.0 and "disabledepth" not in lowered_mat:
        out["depth_bias_alpha"] = depth_bias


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
    unmodelled: list = []
    _shipped_layer(values, splines, textures, out, unmodelled, material_name=str(material.get("name") or ""))
    for label in sorted(values):
        if label in SHIPPED_NAMES:
            continue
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
        if label in SHIPPED_NAMES:
            continue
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
    if "fresnel_power" in out and not isinstance(out["fresnel_power"], list):
        out["fresnel_power"] = min(16.0, max(-16.0, float(out["fresnel_power"])))
    if "distortion" in out and not isinstance(out["distortion"], list):
        out["distortion"] = min(1.0, max(-1.0, float(out["distortion"])))
    return out, tuple(dict.fromkeys(unmodelled))


def secondary_note(name: str, secondary: Mapping[str, Any], unmodelled: Sequence[str]) -> str:
    """One status line saying what the preview draws from the secondary layer."""

    labels = {"dissolve": "alpha-test dissolve" if secondary.get("dissolve_source") == "alpha_test" else "dissolve",
              "fresnel_power": "Fresnel (mesh triangles)", "ramp": "colour ramp"}
    drawn = [labels.get(key, key) for key in ("texture", "scroll", "distortion", "dissolve", "fresnel_power", "ramp")
             if key in secondary]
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
