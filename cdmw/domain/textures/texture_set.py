"""Isolated PBR Texture-Set document model and multi-channel compositor (Stage 1).

Maps logical PBR channels (base color, tangent-space normal, roughness,
metalness, AO, emissive, opacity, height, layer mask) onto Crimson Desert's
packed DDS roles while keeping existing production Texture Editor types intact.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Mapping, Optional, Tuple

import numpy as np

PBR_CHANNELS: Tuple[str, ...] = (
    "base_color",
    "normal",
    "roughness",
    "metalness",
    "ao",
    "emissive",
    "opacity",
    "height",
    "layer_mask",
)

SCALAR_CHANNELS: frozenset[str] = frozenset({"roughness", "metalness", "ao", "opacity", "height"})

SUPPORTED_BLEND_MODES: Tuple[str, ...] = (
    "normal",
    "multiply",
    "screen",
    "overlay",
    "darken",
    "lighten",
    "soft_light",
    "hard_light",
    "color_dodge",
    "color_burn",
    "linear_dodge",
    "difference",
    "exclusion",
    "reoriented_normal",
)

_CHANNEL_ALIASES: Dict[str, str] = {
    "albedo": "base_color",
    "base_color": "base_color",
    "normal": "normal",
    "roughness": "roughness",
    "metalness": "metalness",
    "metallic": "metalness",
    "ao": "ao",
    "occlusion": "ao",
    "emissive": "emissive",
    "opacity": "opacity",
    "height": "height",
    "layer_mask": "layer_mask",
}

_DEFAULT_CHANNEL_RGBA: Dict[str, Tuple[float, float, float, float]] = {
    "base_color": (0.0, 0.0, 0.0, 0.0),
    "normal": (0.5, 0.5, 1.0, 1.0),
    "roughness": (0.5, 0.5, 0.5, 1.0),
    "metalness": (0.0, 0.0, 0.0, 1.0),
    "ao": (1.0, 1.0, 1.0, 1.0),
    "emissive": (0.0, 0.0, 0.0, 1.0),
    "opacity": (1.0, 1.0, 1.0, 1.0),
    "height": (0.5, 0.5, 0.5, 1.0),
    "layer_mask": (0.0, 0.0, 0.0, 1.0),
}


@dataclass(slots=True)
class TextureSetLayer:
    """Single fill or paint layer operating across one or more PBR channels."""

    layer_id: str
    name: str
    kind: str = "paint"
    visible: bool = True
    opacity: float = 1.0
    enabled_channels: frozenset[str] = field(default_factory=lambda: frozenset({"base_color"}))
    channel_blend_modes: Dict[str, str] = field(default_factory=dict)
    fill_values: Dict[str, Tuple[float, ...]] = field(default_factory=dict)
    channel_pixels: Dict[str, np.ndarray] = field(default_factory=dict)
    mask: Optional[np.ndarray] = None
    mask_enabled: bool = True
    mask_inverted: bool = False


@dataclass(slots=True)
class TextureSetDocument:
    """In-memory multi-channel PBR texture set backed by Crimson Desert DDS roles.

    ``base_channels`` holds the opened maps as uint8 (or float 0 to 1) and is never written to.
    """

    width: int
    height: int
    base_channels: Dict[str, np.ndarray] = field(default_factory=dict)
    layers: list[TextureSetLayer] = field(default_factory=list)
    source_maps: Dict[str, np.ndarray] = field(default_factory=dict)
    two_channel_normal: bool = False
    #: The file each map of ``source_maps`` was opened from.
    source_paths: Dict[str, Path] = field(default_factory=dict)


def _validate_dimensions(width: int, height: int) -> Tuple[int, int]:
    w = int(width)
    h = int(height)
    if w <= 0 or h <= 0:
        raise ValueError(f"TextureSetDocument requires positive dimensions, got {w}x{h}")
    return w, h


def _to_uint8_rgba(image: np.ndarray, width: int, height: int) -> np.ndarray:
    arr = np.asarray(image)
    if arr.ndim == 2:
        if arr.shape != (height, width):
            raise ValueError(f"Expected {height}x{width}, got {arr.shape}")
        gray = _to_uint8_channel(arr)
        rgba = np.empty((height, width, 4), dtype=np.uint8)
        rgba[..., 0] = gray
        rgba[..., 1] = gray
        rgba[..., 2] = gray
        rgba[..., 3] = 255
        return rgba
    if arr.ndim != 3 or arr.shape[:2] != (height, width) or arr.shape[2] not in (3, 4):
        raise ValueError(f"Expected ({height}, {width}, 3|4), got {arr.shape}")
    rgba = np.empty((height, width, 4), dtype=np.uint8)
    for idx in range(3):
        rgba[..., idx] = _to_uint8_channel(arr[..., idx])
    rgba[..., 3] = _to_uint8_channel(arr[..., 3]) if arr.shape[2] == 4 else 255
    return rgba


def _to_uint8_channel(channel: np.ndarray) -> np.ndarray:
    if channel.dtype == np.uint8:
        return np.ascontiguousarray(channel)
    arr = np.asarray(channel, dtype=np.float32)
    if float(np.nanmax(arr)) <= 1.0 and float(np.nanmin(arr)) >= 0.0:
        arr = arr * 255.0
    return np.clip(np.round(arr), 0.0, 255.0).astype(np.uint8)


def _to_float_rgba(image: np.ndarray, width: int, height: int) -> np.ndarray:
    arr = np.asarray(image)
    if arr.ndim == 2:
        if arr.shape != (height, width):
            raise ValueError(f"Expected {height}x{width}, got {arr.shape}")
        scalar = _normalize_float_array(arr)
        out = np.empty((height, width, 4), dtype=np.float32)
        out[..., 0] = scalar
        out[..., 1] = scalar
        out[..., 2] = scalar
        out[..., 3] = 1.0
        return out
    if arr.ndim != 3 or arr.shape[:2] != (height, width):
        raise ValueError(f"Expected spatial shape ({height}, {width}), got {arr.shape}")
    channels = arr.shape[2]
    if channels == 1:
        scalar = _normalize_float_array(arr[..., 0])
        out = np.empty((height, width, 4), dtype=np.float32)
        out[..., :3] = scalar[..., None]
        out[..., 3] = 1.0
        return out
    if channels == 2:
        val = _normalize_float_array(arr[..., 0])
        alpha = _normalize_float_array(arr[..., 1])
        out = np.empty((height, width, 4), dtype=np.float32)
        out[..., :3] = val[..., None]
        out[..., 3] = alpha
        return out
    if channels in (3, 4):
        rgb = _normalize_float_array(arr[..., :3])
        out = np.empty((height, width, 4), dtype=np.float32)
        out[..., :3] = rgb
        out[..., 3] = _normalize_float_array(arr[..., 3]) if channels == 4 else 1.0
        return out
    raise ValueError(f"Unsupported channel count {channels}")


def _normalize_float_array(arr: np.ndarray) -> np.ndarray:
    if arr.dtype == np.uint8:
        return arr.astype(np.float32) / np.float32(255.0)
    return np.clip(np.asarray(arr, dtype=np.float32), 0.0, 1.0)


def _reconstruct_normal_from_rg(normal_rgba: np.ndarray) -> np.ndarray:
    nx = normal_rgba[..., 0].astype(np.float32) * np.float32(2.0 / 255.0) - np.float32(1.0)
    ny = normal_rgba[..., 1].astype(np.float32) * np.float32(2.0 / 255.0) - np.float32(1.0)
    nz_sq = np.maximum(0.0, 1.0 - (nx * nx + ny * ny))
    nz = np.sqrt(nz_sq)
    vec = np.stack((nx, ny, nz), axis=-1)
    norm = np.linalg.norm(vec, axis=-1, keepdims=True)
    safe = np.where(norm > 1e-6, norm, 1.0)
    unit = vec / safe
    out = np.empty((normal_rgba.shape[0], normal_rgba.shape[1], 4), dtype=np.float32)
    out[..., :3] = np.clip(unit * 0.5 + 0.5, 0.0, 1.0)
    out[..., 3] = 1.0
    return out


def _normalize_tangent_normals_01(normals_01: np.ndarray) -> np.ndarray:
    vec = normals_01 * np.float32(2.0) - np.float32(1.0)
    length = np.linalg.norm(vec, axis=-1, keepdims=True)
    default_n = np.zeros_like(vec)
    default_n[..., 2] = 1.0
    unit = np.where(length > 1e-6, vec / np.where(length > 1e-6, length, 1.0), default_n)
    return np.clip(unit * 0.5 + 0.5, 0.0, 1.0)


def unpack_packed_maps_to_texture_set(
    width: int,
    height: int,
    source_maps: Mapping[str, np.ndarray],
    *,
    two_channel_normal: bool = False,
) -> TextureSetDocument:
    """Create a TextureSetDocument from Crimson Desert packed or dedicated DDS maps."""
    w, h = _validate_dimensions(width, height)
    stored_sources: Dict[str, np.ndarray] = {}
    base_channels: Dict[str, np.ndarray] = {}

    for raw_key, raw_array in source_maps.items():
        key = str(raw_key or "").strip().lower()
        rgba_u8 = _to_uint8_rgba(raw_array, w, h)
        stored_sources[key] = rgba_u8
        if key == "material":
            base_channels["roughness"] = rgba_u8[..., 1]
            base_channels["metalness"] = rgba_u8[..., 2]
            continue
        canonical = _CHANNEL_ALIASES.get(key)
        if canonical is None:
            continue
        base_channels[canonical] = rgba_u8[..., 0] if canonical in SCALAR_CHANNELS else rgba_u8

    if "base_color" in base_channels and "opacity" not in base_channels:
        base_channels["opacity"] = base_channels["base_color"][..., 3]

    return TextureSetDocument(
        width=w,
        height=h,
        base_channels=base_channels,
        layers=[],
        source_maps=stored_sources,
        two_channel_normal=bool(two_channel_normal),
    )


def _reoriented_normal_blend(dst_01: np.ndarray, src_01: np.ndarray) -> np.ndarray:
    n1 = dst_01 * np.float32(2.0) - np.float32(1.0)
    n2 = src_01 * np.float32(2.0) - np.float32(1.0)
    t = n1.copy()
    t[..., 2] = t[..., 2] + np.float32(1.0)
    u = n2.copy()
    u[..., 0] = -u[..., 0]
    u[..., 1] = -u[..., 1]
    dot_tu = np.sum(t * u, axis=-1, keepdims=True)
    r = t * dot_tu - u * t[..., 2:3]
    length = np.linalg.norm(r, axis=-1, keepdims=True)
    valid = (t[..., 2:3] > 1e-6) & (length > 1e-6)
    safe_len = np.where(valid, length, 1.0)
    blended = np.where(valid, r / safe_len, n2)
    return np.clip(blended * np.float32(0.5) + np.float32(0.5), 0.0, 1.0)


def _blend_rgb(dst: np.ndarray, src: np.ndarray, mode: str) -> np.ndarray:
    key = (mode or "normal").strip().lower()
    if key == "normal":
        return src
    if key == "multiply":
        return dst * src
    if key == "screen":
        return 1.0 - (1.0 - dst) * (1.0 - src)
    if key == "overlay":
        return np.where(dst <= 0.5, 2.0 * dst * src, 1.0 - 2.0 * (1.0 - dst) * (1.0 - src))
    if key == "darken":
        return np.minimum(dst, src)
    if key == "lighten":
        return np.maximum(dst, src)
    if key == "soft_light":
        low = dst - (1.0 - 2.0 * src) * dst * (1.0 - dst)
        d = np.where(dst <= 0.25, ((16.0 * dst - 12.0) * dst + 4.0) * dst, np.sqrt(np.maximum(dst, 0.0)))
        high = dst + (2.0 * src - 1.0) * (d - dst)
        return np.where(src <= 0.5, low, high)
    if key == "hard_light":
        return np.where(src <= 0.5, 2.0 * dst * src, 1.0 - 2.0 * (1.0 - dst) * (1.0 - src))
    if key == "color_dodge":
        denom = np.maximum(1e-6, 1.0 - src)
        return np.where(dst <= 0.0, 0.0, np.where(src >= 1.0, 1.0, np.minimum(1.0, dst / denom)))
    if key == "color_burn":
        denom = np.maximum(1e-6, src)
        return np.where(dst >= 1.0, 1.0, np.where(src <= 0.0, 0.0, 1.0 - np.minimum(1.0, (1.0 - dst) / denom)))
    if key == "linear_dodge":
        return np.minimum(1.0, dst + src)
    if key == "difference":
        return np.abs(dst - src)
    if key == "exclusion":
        return dst + src - 2.0 * dst * src
    if key == "reoriented_normal":
        return _reoriented_normal_blend(dst, src)
    raise ValueError(f"Unsupported blend mode: {mode}")


def _resolve_layer_mask(layer: TextureSetLayer, width: int, height: int) -> Optional[np.ndarray]:
    if not layer.mask_enabled or layer.mask is None:
        return None
    arr = np.asarray(layer.mask)
    if arr.ndim == 3:
        if arr.shape[:2] != (height, width):
            raise ValueError(f"Mask spatial shape mismatch: expected {height}x{width}, got {arr.shape[:2]}")
        mask_f = _normalize_float_array(arr[..., 3] if arr.shape[2] == 4 else arr[..., 0])
    elif arr.ndim == 2:
        if arr.shape != (height, width):
            raise ValueError(f"Mask shape mismatch: expected {height}x{width}, got {arr.shape}")
        mask_f = _normalize_float_array(arr)
    else:
        raise ValueError(f"Unsupported mask dimensions: {arr.shape}")
    return (1.0 - mask_f) if layer.mask_inverted else mask_f


def _expand_fill_tuple(value: Tuple[float, ...], channel: str) -> Tuple[float, float, float, float]:
    if len(value) == 1:
        v = float(np.clip(value[0], 0.0, 1.0))
        return (v, v, v, 1.0)
    if len(value) == 2:
        v = float(np.clip(value[0], 0.0, 1.0))
        a = float(np.clip(value[1], 0.0, 1.0))
        return (v, v, v, a)
    if len(value) == 3:
        r, g, b = (float(np.clip(x, 0.0, 1.0)) for x in value)
        return (r, g, b, 1.0)
    if len(value) == 4:
        r, g, b, a = (float(np.clip(x, 0.0, 1.0)) for x in value)
        if channel in SCALAR_CHANNELS:
            return (r, r, r, a)
        return (r, g, b, a)
    raise ValueError(f"Invalid fill tuple length {len(value)} for channel {channel}")


def layer_paints_channel(layer: TextureSetLayer, channel: str) -> bool:
    """Whether the layer changes the channel when the set is flattened."""
    if not layer.visible or layer.opacity <= 0.0 or channel not in layer.enabled_channels:
        return False
    if layer.kind == "fill":
        return channel in layer.fill_values
    pixels = layer.channel_pixels.get(channel)
    return pixels is not None and bool(np.any(pixels[..., 3]))


def _layer_channel_source(
    layer: TextureSetLayer,
    channel: str,
    width: int,
    height: int,
) -> Optional[np.ndarray]:
    if layer.kind == "fill":
        if channel not in layer.fill_values:
            return None
        rgba = _expand_fill_tuple(layer.fill_values[channel], channel)
        buf = np.empty((height, width, 4), dtype=np.float32)
        buf[..., 0] = rgba[0]
        buf[..., 1] = rgba[1]
        buf[..., 2] = rgba[2]
        buf[..., 3] = rgba[3]
        return buf
    if layer.kind == "paint":
        pixels = layer.channel_pixels.get(channel)
        if pixels is None:
            return None
        rgba = _to_float_rgba(pixels, width, height)
        if channel in SCALAR_CHANNELS:
            rgba[..., 1] = rgba[..., 0]
            rgba[..., 2] = rgba[..., 0]
        return rgba
    raise ValueError(f"Unknown TextureSetLayer kind: {layer.kind}")


def _blend_float_rgba(
    dst: np.ndarray,
    src: np.ndarray,
    *,
    opacity: float,
    blend_mode: str,
    mask: Optional[np.ndarray],
    preserve_hidden_rgb: bool,
    normalize_normal: bool,
) -> np.ndarray:
    alpha_scale = float(np.clip(opacity, 0.0, 1.0))
    src_alpha = src[..., 3:4] * alpha_scale
    if mask is not None:
        src_alpha = src_alpha * mask[..., None]
    if not normalize_normal and not src_alpha.any() and not (preserve_hidden_rgb and src[..., :3].any()):
        return dst  # The layer does not touch this part of the texture.
    dst_alpha = dst[..., 3:4]
    blended_rgb = src[..., :3] * (1.0 - dst_alpha) + _blend_rgb(dst[..., :3], src[..., :3], blend_mode) * dst_alpha
    if normalize_normal:
        blended_rgb = _normalize_tangent_normals_01(blended_rgb)
    out_alpha = src_alpha + dst_alpha * (1.0 - src_alpha)
    safe_alpha = np.where(out_alpha > 1e-6, out_alpha, 1.0)
    out_rgb = (blended_rgb * src_alpha + dst[..., :3] * dst_alpha * (1.0 - src_alpha)) / safe_alpha
    if normalize_normal:
        out_rgb = _normalize_tangent_normals_01(out_rgb)
    out = np.empty_like(dst)
    if preserve_hidden_rgb:
        backdrop_empty = ~np.any(dst > 0.0, axis=-1, keepdims=True)
        hidden_rgb = np.where(backdrop_empty, src[..., :3], dst[..., :3])
    else:
        hidden_rgb = dst[..., :3]
    out[..., :3] = np.where(out_alpha > 1e-6, out_rgb, hidden_rgb)
    out[..., 3:4] = out_alpha
    return out


def _initial_channel_buffer(doc: TextureSetDocument, channel: str) -> np.ndarray:
    base = doc.base_channels.get(channel)
    if base is not None:
        if channel == "normal" and doc.two_channel_normal and base.dtype == np.uint8:
            return _reconstruct_normal_from_rg(base)
        return _to_float_rgba(base, doc.width, doc.height)
    default = _DEFAULT_CHANNEL_RGBA[channel]
    buf = np.empty((doc.height, doc.width, 4), dtype=np.float32)
    buf[..., 0] = default[0]
    buf[..., 1] = default[1]
    buf[..., 2] = default[2]
    buf[..., 3] = default[3]
    return buf


def composite_texture_set_float(doc: TextureSetDocument) -> Dict[str, np.ndarray]:
    """Composite active PBR channels in float32 precision."""
    w, h = _validate_dimensions(doc.width, doc.height)
    active_channels = set(doc.base_channels.keys())
    for layer in doc.layers:
        if layer.visible:
            active_channels.update(layer.enabled_channels)

    ordered = [ch for ch in PBR_CHANNELS if ch in active_channels]
    buffers: Dict[str, np.ndarray] = {ch: _initial_channel_buffer(doc, ch) for ch in ordered}

    for layer in doc.layers:
        if not layer.visible or layer.opacity <= 0.0:
            continue
        mask = _resolve_layer_mask(layer, w, h)
        for ch in ordered:
            if ch not in layer.enabled_channels:
                continue
            src = _layer_channel_source(layer, ch, w, h)
            if src is None:
                continue
            blend_mode = layer.channel_blend_modes.get(ch, "normal")
            buffers[ch] = _blend_float_rgba(
                buffers[ch],
                src,
                opacity=layer.opacity,
                blend_mode=blend_mode,
                mask=mask,
                preserve_hidden_rgb=(ch == "base_color"),
                normalize_normal=(ch == "normal"),
            )
    return buffers


def composite_texture_set(doc: TextureSetDocument) -> Dict[str, np.ndarray]:
    """Composite all active channels in the texture set and convert to uint8 outputs."""
    float_buffers = composite_texture_set_float(doc)
    result: Dict[str, np.ndarray] = {}
    for ch, buf in float_buffers.items():
        if ch in SCALAR_CHANNELS:
            result[ch] = np.clip(np.round(buf[..., 0] * 255.0), 0.0, 255.0).astype(np.uint8)
        else:
            rgba = np.clip(np.round(buf * 255.0), 0.0, 255.0).astype(np.uint8)
            if ch == "normal":
                rgba[..., 3] = 255
            result[ch] = rgba
    return result


def pack_texture_set_to_maps(
    doc: TextureSetDocument,
    composited: Mapping[str, np.ndarray],
    *,
    coverage_mask: Optional[np.ndarray] = None,
    dilation_px: int = 0,
) -> Dict[str, np.ndarray]:
    """Pack composited logical channels back into Crimson Desert DDS role arrays."""
    packed: Dict[str, np.ndarray] = {}
    if "base_color" in composited:
        albedo = np.ascontiguousarray(composited["base_color"], dtype=np.uint8).copy()
        if "opacity" in composited and (
            "opacity" in doc.source_maps or any(layer.visible and "opacity" in layer.enabled_channels for layer in doc.layers)
        ):
            albedo[..., 3] = np.ascontiguousarray(composited["opacity"], dtype=np.uint8)
        packed["albedo"] = albedo

    if "normal" in composited:
        normal = np.ascontiguousarray(composited["normal"], dtype=np.uint8).copy()
        normal[..., 3] = 255
        packed["normal"] = normal

    has_roughness = "roughness" in composited
    has_metalness = "metalness" in composited
    if "material" in doc.source_maps or has_roughness or has_metalness:
        if "material" in doc.source_maps:
            material = doc.source_maps["material"].copy()
            if coverage_mask is not None and int(dilation_px) > 0 and np.any(coverage_mask):
                from cdmw.domain.textures.uv_wireframe_and_dilation import dilate_uv_seams

                material[..., 0] = dilate_uv_seams(material[..., 0], coverage_mask, radius=int(dilation_px))
                material[..., 3] = dilate_uv_seams(material[..., 3], coverage_mask, radius=int(dilation_px))
        else:
            material = np.zeros((doc.height, doc.width, 4), dtype=np.uint8)
            material[..., 0] = 255
            material[..., 1] = 128
            material[..., 2] = 0
            material[..., 3] = 255
        if has_roughness:
            material[..., 1] = np.ascontiguousarray(composited["roughness"], dtype=np.uint8)
        if has_metalness:
            material[..., 2] = np.ascontiguousarray(composited["metalness"], dtype=np.uint8)
        packed["material"] = material

    for extra in ("ao", "emissive", "opacity", "height", "layer_mask"):
        if extra in composited and (extra in doc.source_maps or extra not in ("opacity",) or "albedo" not in packed):
            packed[extra] = np.ascontiguousarray(composited[extra], dtype=np.uint8).copy()
    return packed
