"""CPU-side compositing for Crimson Desert layered Preview Core materials.

Composites Preview Core material graphs (Ver2 ``_colorBlendingMaskTexture``,
Legacy ``SkinnedMeshStandard``/``_maskTexture`` dyes & details, BlendHeight,
Eye, and Hair/Skin surface rules) into standard glTF ``baseColorTexture``,
``metallicRoughnessTexture`` (ORM), and OpenGL ``normalTexture`` PNGs so Blender
displays rich multi-layer materials accurately without custom shaders.
Pure Python + NumPy + Pillow (no Qt dependency), usable from both UI and
headless Blender Bridge workers.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import struct
import tempfile
import threading
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from cdmw.core.atomic_file import atomic_write_bytes
from cdmw.domain.material_layer_uv import (
    IDENTITY_UV_TRANSFORM,
    pac_blend_height_uv_transform,
    pac_blend_layer_surface,
    pac_blend_layer_uv_transform,
    pac_color_bytes,
    pac_grime_blend_bytes,
    pac_grime_uv_transform,
    pac_layer_uv_transform,
    pac_scratch_bytes,
)

DEFAULT_LAYER_BAKE_MAX_SIZE = 4096
DEFAULT_GLB_LAYER_BAKE_PIXEL_BUDGET = 68 * 1024 * 1024
_GLB_BAKE_RES_LADDER = (4096, 2048, 1024, 512)
_SAMPLE_STRIP_ROWS = 256
_SAMPLE_MASK_CHUNK = 524_288
_CHANNEL_INDEX = {"r": 0, "g": 1, "b": 2}

_CV2_SENTINEL = object()
_cv2_cached: Any = _CV2_SENTINEL
_LUT_LOCK = threading.Lock()
_SRGB_TO_LIN_LUT: Any = None
_LIN_TO_SRGB_LUT: Any = None
_LEGACY_DYE_FAMILIES = frozenset(
    {
        "skinnedmeshstandard",
        "skinnedmeshcloth",
        "skinnedmeshfur",
        "skinnedmeshemissive",
        "skinnedmeshamplifiedglare",
        "skinnedmeshwing",
        "skinnedmeshposter",
    }
)
_VER2_FAMILIES = frozenset(
    {
        "skinnedmeshstandard_ver2",
        "skinnedmeshcloth_ver2",
        "skinnedmeshfur_ver2",
        "skinnedmeshemissive_ver2",
        "skinnedmeshamplifiedglare_ver2",
        "skinnedmeshstaticstandard",
        "skinnedmeshsail_ver2",
        "skinnedmeshtorncloth_ver2",
        "skinnedmeshwing_ver2",
        "skinnedmeshposter_ver2",
        "meshstandard_ver2",
    }
)
_BLEND_HEIGHT_FAMILIES = frozenset(
    {
        "skinnedmeshblendheight",
        "skinnedmeshstaticblendheight",
    }
)
_EYE_PROPERTY_DEFAULTS = (0x80401A00, 0xFF00FFFF, 0x0000FF00)


def _clamp01(value: object, default: float = 0.0) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(num):
        return default
    return max(0.0, min(1.0, num))


def _finite_float(value: object, default: float = 0.0) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return num if math.isfinite(num) else default


def _resolve_int(val: object, default: int) -> int:
    try:
        return int(str(val).strip(), 0) if isinstance(val, str) else int(val)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return default


def _byte4_floats(word: int) -> tuple[float, float, float, float]:
    return tuple(((int(word) >> (8 * i)) & 255) / 255.0 for i in range(4))  # type: ignore[return-value]


def _resolve_pkg_path(raw: object, package_dir: Path | None) -> Path | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        cand = Path(text)
        if cand.is_absolute():
            return cand if cand.is_file() else None
        if package_dir is not None:
            resolved = package_dir / cand
            return resolved if resolved.is_file() else None
    except OSError:
        return None
    return None


def _layer_resource_path(layer: Mapping[str, Any] | None, role: str, package_dir: Path | None) -> Path | None:
    if not isinstance(layer, Mapping):
        return None
    direct = layer.get(f"{role}_source")
    if direct:
        found = _resolve_pkg_path(direct, package_dir)
        if found is not None:
            return found
    nested = layer.get(role)
    if isinstance(nested, Mapping):
        found = _resolve_pkg_path(nested.get("source") or nested.get("path"), package_dir)
        if found is not None:
            return found
    elif isinstance(nested, str):
        found = _resolve_pkg_path(nested, package_dir)
        if found is not None:
            return found
    return None


def _dds_slot_path(batch: Mapping[str, Any], slot: str, package_dir: Path | None) -> Path | None:
    dds_textures = batch.get("dds_textures")
    if isinstance(dds_textures, Mapping):
        desc = dds_textures.get(slot)
        raw = desc.get("source_path") or desc.get("path") if isinstance(desc, Mapping) else desc
        found = _resolve_pkg_path(raw, package_dir)
        if found is not None:
            return found
    raw_textures = batch.get("textures")
    if isinstance(raw_textures, Mapping):
        desc = raw_textures.get(slot)
        raw = desc.get("path") if isinstance(desc, Mapping) else desc
        found = _resolve_pkg_path(raw, package_dir)
        if found is not None:
            return found
    return None


def _cv2_module():
    global _cv2_cached
    if _cv2_cached is _CV2_SENTINEL:
        try:
            import cv2  # type: ignore[import-not-found]
        except Exception:  # noqa: BLE001
            _cv2_cached = None
        else:
            _cv2_cached = cv2
    return _cv2_cached


def _ensure_srgb_luts(np):
    global _SRGB_TO_LIN_LUT, _LIN_TO_SRGB_LUT
    s2l = _SRGB_TO_LIN_LUT
    l2s = _LIN_TO_SRGB_LUT
    if s2l is not None and l2s is not None:
        return s2l, l2s
    with _LUT_LOCK:
        if _SRGB_TO_LIN_LUT is None or _LIN_TO_SRGB_LUT is None:
            x = np.linspace(0.0, 1.0, 65536, dtype=np.float32)
            _SRGB_TO_LIN_LUT = np.where(
                x <= np.float32(0.04045),
                x / np.float32(12.92),
                np.power((x + np.float32(0.055)) / np.float32(1.055), np.float32(2.4)),
            ).astype(np.float32)
            _LIN_TO_SRGB_LUT = np.where(
                x <= np.float32(0.0031308),
                x * np.float32(12.92),
                np.float32(1.055) * np.power(np.maximum(x, np.float32(1e-12)), np.float32(1.0 / 2.4)) - np.float32(0.055),
            ).astype(np.float32)
        return _SRGB_TO_LIN_LUT, _LIN_TO_SRGB_LUT


def _srgb_to_linear_scalar(value: float) -> float:
    c = max(0.0, min(1.0, float(value)))
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _srgb_to_linear_np(np, arr):
    s2l, _l2s = _ensure_srgb_luts(np)
    idx = (np.clip(arr, np.float32(0.0), np.float32(1.0)) * np.float32(65535.0) + np.float32(0.5)).astype(np.int32)
    return s2l[idx]


def _linear_to_srgb_np(np, arr):
    _s2l, l2s = _ensure_srgb_luts(np)
    idx = (np.clip(arr, np.float32(0.0), np.float32(1.0)) * np.float32(65535.0) + np.float32(0.5)).astype(np.int32)
    return l2s[idx]


def _overlay_blend_np(np, base, blend):
    return np.where(
        base < 0.5,
        2.0 * base * blend,
        1.0 - 2.0 * (1.0 - base) * (1.0 - blend),
    )


def _apply_layer_tint_np(np, color_lin, tint_rgba: Sequence[float]):
    """Match WGSL `layer_tint`: desaturate 80%, sRGB Photoshop overlay, mix by alpha."""
    alpha = max(0.0, min(1.0, float(tint_rgba[3])))
    if alpha <= 1e-5:
        return color_lin
    tint_rgb = np.array([float(tint_rgba[0]), float(tint_rgba[1]), float(tint_rgba[2])], dtype=np.float32)
    luma = (
        color_lin[..., 0] * 0.299 + color_lin[..., 1] * 0.587 + color_lin[..., 2] * 0.114
    )[..., None]
    grey = color_lin * 0.2 + luma * 0.8
    grey_srgb = _linear_to_srgb_np(np, grey)
    overlay = _overlay_blend_np(np, grey_srgb, tint_rgb)
    tinted_lin = _srgb_to_linear_np(np, overlay)
    return color_lin * (1.0 - alpha) + tinted_lin * alpha


def _legacy_dye_np(np, base_lin, mask_rgba, seeds: Sequence[Sequence[float]]):
    """Match WGSL `legacy_dye`: seeds mixed by mask RGB, overlaid over mask.a."""
    mr = mask_rgba[..., 0:1]
    mg = mask_rgba[..., 1:2]
    mb = mask_rgba[..., 2:3]
    ma = mask_rgba[..., 3:4]
    s0 = np.array(seeds[0][:4], dtype=np.float32)
    s1 = np.array(seeds[1][:4], dtype=np.float32)
    s2 = np.array(seeds[2][:4], dtype=np.float32)
    c = s0 * mr
    c = c * (1.0 - mg) + s1 * mg
    c = c * (1.0 - mb) + s2 * mb
    amount = np.clip(c[..., 3:4], 0.0, 1.0)
    dyed_srgb = _overlay_blend_np(np, ma, np.clip(c[..., :3], 0.0, 1.0))
    dyed_lin = _srgb_to_linear_np(np, dyed_srgb)
    return base_lin * (1.0 - amount) + dyed_lin * amount


def _layer_dye_linear_np(np, color_lin, dye_rgba_lin: Sequence[float], mean_luma: float, opacity: float):
    """Match WGSL `layer_dye` for Mode 2 (linear tint scaled by luminance / mean)."""
    amount = max(0.0, min(1.0, float(dye_rgba_lin[3]) * float(opacity)))
    if amount <= 1e-5:
        return color_lin
    dye_rgb = np.array(dye_rgba_lin[:3], dtype=np.float32)
    luma = (
        color_lin[..., 0] * 0.2126 + color_lin[..., 1] * 0.7152 + color_lin[..., 2] * 0.0722
    )[..., None]
    scaled = np.clip(dye_rgb * luma / max(float(mean_luma), 1e-4), 0.0, 1.0)
    return color_lin * (1.0 - amount) + scaled * amount


def _safe_normalize_np(np, vec, fallback=(0.0, 0.0, 1.0)):
    len_sq = np.sum(vec * vec, axis=-1, keepdims=True)
    inv = np.where(len_sq > 1e-8, 1.0 / np.sqrt(np.maximum(len_sq, 1e-8)), 0.0)
    fb = np.array(fallback, dtype=np.float32)
    return np.where(len_sq > 1e-8, vec * inv, fb)


def _unpack_normal_np(np, rgba):
    """Convert OpenGL +Y RGBA [0..1] to unit tangent-space XYZ in [-1..1]."""
    xy = rgba[..., :2] * 2.0 - 1.0
    b = rgba[..., 2] * 2.0 - 1.0
    z_rec = np.sqrt(np.maximum(0.0, 1.0 - xy[..., 0] * xy[..., 0] - xy[..., 1] * xy[..., 1]))
    # If B was 0 (raw un-reconstructed two-channel texture), b == -1 -> reconstruct z
    use_rec = (rgba[..., 2] <= 1e-3) | (rgba[..., 2] >= 0.999)
    z = np.where(use_rec, z_rec, b)
    n = np.stack((xy[..., 0], xy[..., 1], z), axis=-1).astype(np.float32)
    return _safe_normalize_np(np, n)


def _rotate_layer_normal_np(np, n, uv_transform: Sequence[float]):
    """Match WGSL `layer_normal` XY rotation by affine matrix."""
    a0, a1, a2, a3 = (float(uv_transform[i]) for i in range(4))
    lx = max(math.hypot(a0, a1), 1e-5)
    ly = max(math.hypot(a2, a3), 1e-5)
    nx = n[..., 0]
    ny = n[..., 1]
    rx = (a0 * nx + a1 * ny) / lx
    ry = (a2 * nx + a3 * ny) / ly
    return _safe_normalize_np(np, np.stack((rx, ry, n[..., 2]), axis=-1).astype(np.float32))


def _rotate_blend_symbol_normal_np(np, n, cos_a: float, sin_a: float):
    """Match WGSL `blend_layer_normal` XY rotation."""
    nx = n[..., 0]
    ny = n[..., 1]
    rx = nx * cos_a + ny * sin_a
    ry = -nx * sin_a + ny * cos_a
    return _safe_normalize_np(np, np.stack((rx, ry, n[..., 2]), axis=-1).astype(np.float32))


def _ver2_layer_normal_np(np, n, d):
    """Match WGSL `ver2_layer_normal`."""
    out = np.stack(
        (
            (d[..., 1] + d[..., 2]) * n[..., 0] + d[..., 0] * n[..., 2],
            (d[..., 0] + d[..., 2]) * n[..., 1] + d[..., 1] * n[..., 2],
            d[..., 2] * n[..., 2] - d[..., 0] * n[..., 0] - d[..., 1] * n[..., 1],
        ),
        axis=-1,
    ).astype(np.float32)
    return _safe_normalize_np(np, out, fallback=(0.0, 0.0, 1.0))


def _layer_rnm_np(np, base, detail):
    """Match WGSL `layer_rnm` Reoriented Normal Mapping."""
    t = base + np.array([0.0, 0.0, 1.0], dtype=np.float32)
    u = detail * np.array([-1.0, -1.0, 1.0], dtype=np.float32)
    dot_tu = np.sum(t * u, axis=-1, keepdims=True)
    tz = np.maximum(t[..., 2:3], 1e-5)
    res = t * (dot_tu / tz) - u
    return _safe_normalize_np(np, res)


def _predecode_dds_batch(
    dds_paths: Sequence[Path],
    png_cache_dir: Path,
    *,
    is_normal: bool = False,
) -> dict[Path, Path]:
    """Batch-decode unique `.dds` inputs once via DirectXTex and cache PNG copies."""

    out: dict[Path, Path] = {}
    missing_paths: list[tuple[Path, str, Path]] = []
    seen: set[Path] = set()
    png_cache_dir.mkdir(parents=True, exist_ok=True)
    slot_kind = "normal" if is_normal else "base"
    normal_space = "green_up" if is_normal else "directx"
    for raw_path in dds_paths:
        try:
            resolved = raw_path.expanduser().resolve()
        except OSError:
            resolved = raw_path
        if resolved in seen or resolved.suffix.lower() != ".dds" or not resolved.is_file():
            continue
        seen.add(resolved)
        try:
            st = resolved.stat()
            sig = f"{resolved}|{int(st.st_size)}|{int(st.st_mtime_ns)}|{slot_kind}|{normal_space}"
        except OSError:
            sig = f"{resolved}|{slot_kind}|{normal_space}"
        digest = hashlib.sha256(sig.encode("utf-8")).hexdigest()[:20]
        cached_png = png_cache_dir / f"{digest}_{slot_kind}.png"
        if cached_png.is_file() and cached_png.stat().st_size > 0:
            out[resolved] = cached_png
        else:
            missing_paths.append((resolved, digest, cached_png))

    if not missing_paths:
        return out

    try:
        from cdmw.core.texture_native import (
            directxtex_preview_result_key,
            ensure_directxtex_dds_preview_pngs,
        )
    except Exception:  # noqa: BLE001
        return out

    jobs: list[dict[str, object]] = []
    job_map: list[tuple[Path, Path, str]] = []
    for resolved, _digest, cached_png in missing_paths:
        job_key = directxtex_preview_result_key(
            resolved,
            max_dimension=0,
            slot_kind=slot_kind,
            srgb="auto",
            normal_space=normal_space,
            requested_mip=0,
            output_pixel_type="rgba8",
        )
        jobs.append(
            {
                "dds_path": str(resolved),
                "max_dimension": 0,
                "slot_kind": slot_kind,
                "srgb": "auto",
                "normal_space": normal_space,
                "requested_mip": 0,
                "output_pixel_type": "rgba8",
            }
        )
        job_map.append((resolved, cached_png, job_key))

    try:
        results = ensure_directxtex_dds_preview_pngs(jobs, include_job_keys=True)
    except Exception:  # noqa: BLE001
        return out

    from cdmw.modding.mesh_interchange_materials import (
        _is_two_channel_dds,
        _with_reconstructed_normal_z,
    )
    from PIL import Image

    for resolved, cached_png, job_key in job_map:
        decoded_raw = results.get(job_key)
        if decoded_raw is None:
            continue
        decoded_path = Path(decoded_raw)
        if not decoded_path.is_file():
            continue
        try:
            if is_normal and _is_two_channel_dds(resolved):
                with Image.open(decoded_path) as img:
                    fixed = _with_reconstructed_normal_z(img.convert("RGBA"))
                buf = io.BytesIO()
                fixed.save(buf, format="PNG", compress_level=1)
                atomic_write_bytes(cached_png, buf.getvalue(), durable=False)
            else:
                atomic_write_bytes(cached_png, decoded_path.read_bytes(), durable=False)
            out[resolved] = cached_png
        except OSError:
            out[resolved] = decoded_path
    return out


def _decode_rgba_cached(
    path: Path,
    cache: dict[tuple[Path, bool], Any] | dict[Path, Any],
    predecoded_pngs: Mapping[Path, Path] | None = None,
    *,
    is_normal: bool = False,
    cache_lock: threading.Lock | None = None,
):
    key_path = path.resolve()
    if cache_lock is not None:
        key: Any = (key_path, is_normal)
        with cache_lock:
            cached = cache.get(key)  # type: ignore[arg-type]
    else:
        key = (key_path, is_normal) if not cache or isinstance(next(iter(cache)), tuple) else key_path
        cached = cache.get(key)  # type: ignore[arg-type]
    if cached is not None:
        return cached
    import numpy as np
    from PIL import Image

    predecoded = predecoded_pngs.get(key_path) if predecoded_pngs else None
    if predecoded is not None and predecoded.is_file():
        with Image.open(predecoded) as img:
            arr = np.asarray(img.convert("RGBA"), dtype=np.float32) / 255.0
    else:
        from cdmw.modding.mesh_interchange_materials import _decode_non_png_to_rgba

        img = _decode_non_png_to_rgba(key_path, key_path.read_bytes(), is_normal=is_normal)
        arr = np.asarray(img.convert("RGBA"), dtype=np.float32) / 255.0
    if cache_lock is not None:
        with cache_lock:
            existing = cache.get(key)  # type: ignore[arg-type]
            if existing is not None:
                return existing
            cache[key] = arr  # type: ignore[index]
    else:
        cache[key] = arr  # type: ignore[index]
    return arr


def _image_dimensions(path: Path | None, predecoded: Mapping[Path, Path] | None = None) -> tuple[int, int] | None:
    """Return (width, height) from image/DDS headers without decoding full pixel buffers."""
    if path is None:
        return None
    try:
        resolved = path.expanduser().resolve()
    except OSError:
        resolved = path
    if resolved.suffix.lower() == ".dds" and resolved.is_file():
        try:
            with resolved.open("rb") as stream:
                header = stream.read(20)
            if len(header) >= 20 and header[:4] == b"DDS ":
                height, width = struct.unpack_from("<II", header, 12)
                if width > 0 and height > 0:
                    return int(width), int(height)
        except OSError:
            pass
    candidate = predecoded.get(resolved) if predecoded else None
    source = candidate if (candidate is not None and candidate.is_file()) else resolved
    if not source.is_file():
        return None
    try:
        from PIL import Image

        with Image.open(source) as img:
            width, height = int(img.width), int(img.height)
            return (width, height) if width > 0 and height > 0 else None
    except (OSError, ValueError):
        return None


def _sample_uv_grid_np(np, src_rgba, out_w: int, out_h: int, lu, lv):
    del out_w, out_h
    sh, sw = src_rgba.shape[:2]
    lu32 = lu if getattr(lu, "dtype", None) == np.float32 else np.asarray(lu, dtype=np.float32)
    lv32 = lv if getattr(lv, "dtype", None) == np.float32 else np.asarray(lv, dtype=np.float32)
    fx = lu32 * np.float32(sw) - np.float32(0.5)
    fy = lv32 * np.float32(sh) - np.float32(0.5)
    x0 = np.floor(fx).astype(np.int32)
    y0 = np.floor(fy).astype(np.int32)
    wx = (fx - x0)[..., None]
    wy = (fy - y0)[..., None]

    sw32 = np.int32(sw)
    sh32 = np.int32(sh)
    one32 = np.int32(1)
    if sw & (sw - 1) == 0:
        sw_mask = np.int32(sw - 1)
        x0_w = x0 & sw_mask
        x1_w = (x0 + one32) & sw_mask
    else:
        x0_w = x0 % sw32
        x1_w = (x0 + one32) % sw32
    if sh & (sh - 1) == 0:
        sh_mask = np.int32(sh - 1)
        y0_w = y0 & sh_mask
        y1_w = (y0 + one32) & sh_mask
    else:
        y0_w = y0 % sh32
        y1_w = (y0 + one32) % sh32

    src_c = np.ascontiguousarray(src_rgba)
    flat = src_c.reshape(-1, src_c.shape[-1])
    row0 = y0_w * sw32
    row1 = y1_w * sw32
    omx = np.float32(1.0) - wx
    omy = np.float32(1.0) - wy
    out = flat[row0 + x0_w]
    out *= omx * omy
    tmp = flat[row0 + x1_w]
    tmp *= wx * omy
    out += tmp
    tmp = flat[row1 + x0_w]
    tmp *= omx * wy
    out += tmp
    tmp = flat[row1 + x1_w]
    tmp *= wx * wy
    out += tmp
    return out


def _warp_tiled_cv2(
    np,
    src_c,
    out_w: int,
    out_h: int,
    uv_transform: Sequence[float],
    *,
    x0: int = 0,
    y0: int = 0,
    dst_w: int | None = None,
    dst_h: int | None = None,
):
    """Fast wrapped affine sampling via OpenCV; returns None to fall back to NumPy."""
    cv2 = _cv2_module()
    if cv2 is None or getattr(src_c, "ndim", 0) != 3:
        return None
    sh, sw, ch = src_c.shape
    w_out = int(out_w if dst_w is None else dst_w)
    h_out = int(out_h if dst_h is None else dst_h)
    if sw <= 0 or sh <= 0 or ch not in (1, 2, 3, 4) or w_out <= 0 or h_out <= 0:
        return None
    if w_out >= 32767 or h_out >= 32767:
        return None
    a0, a1, a2, a3, tx, ty = (float(uv_transform[i]) for i in range(6))
    m00 = a0 * sw / float(out_w)
    m01 = a2 * sw / float(out_h)
    m10 = a1 * sh / float(out_w)
    m11 = a3 * sh / float(out_h)
    if max(abs(m00) * w_out + abs(m01) * h_out, abs(m10) * w_out + abs(m11) * h_out) >= 1_000_000.0:
        return None
    m02 = (((a0 * (x0 + 0.5) / float(out_w) + a2 * (y0 + 0.5) / float(out_h) + tx) % 1.0) * sw) - 0.5
    m12 = (((a1 * (x0 + 0.5) / float(out_w) + a3 * (y0 + 0.5) / float(out_h) + ty) % 1.0) * sh) - 0.5
    if m02 < 0.0:
        m02 += sw
    if m12 < 0.0:
        m12 += sh
    mat = np.array([[m00, m01, m02], [m10, m11, m12]], dtype=np.float64)
    src_f32 = src_c if (src_c.dtype == np.float32 and src_c.flags["C_CONTIGUOUS"]) else np.ascontiguousarray(src_c, dtype=np.float32)
    try:
        warped = cv2.warpAffine(
            src_f32,
            mat,
            (w_out, h_out),
            flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
            borderMode=cv2.BORDER_WRAP,
        )
    except cv2.error:
        return None
    if ch == 1 and warped.ndim == 2:
        warped = warped[..., None]
    return warped


def _sample_tiled_rgba_np(np, src_rgba, out_w: int, out_h: int, uv_transform: Sequence[float]):
    """Bilinearly sample wrapped UVs `u' = a0*u + a2*v + a4, v' = a1*u + a3*v + a5`."""
    src_c = np.ascontiguousarray(src_rgba)
    warped = _warp_tiled_cv2(np, src_c, out_w, out_h, uv_transform)
    if warped is not None:
        return warped
    a0, a1, a2, a3, tx, ty = (float(uv_transform[i]) for i in range(6))
    coord_dtype = np.float64 if max(abs(a0), abs(a1), abs(a2), abs(a3), abs(tx), abs(ty)) > 1024.0 else np.float32
    ux = (np.arange(out_w, dtype=coord_dtype) + 0.5) / float(out_w)
    out = np.empty((out_h, out_w, src_c.shape[-1]), dtype=np.float32)
    for y0 in range(0, out_h, _SAMPLE_STRIP_ROWS):
        y1 = min(out_h, y0 + _SAMPLE_STRIP_ROWS)
        vy = (np.arange(y0, y1, dtype=coord_dtype) + 0.5) / float(out_h)
        lu = (a0 * ux[None, :] + a2 * vy[:, None] + tx) % 1.0
        lv = (a1 * ux[None, :] + a3 * vy[:, None] + ty) % 1.0
        out[y0:y1] = _sample_uv_grid_np(np, src_c, out_w, y1 - y0, lu, lv)
    return out


def _sample_tiled_masked_rgba_np(
    np,
    src_rgba,
    out_w: int,
    out_h: int,
    uv_transform: Sequence[float],
    ys,
    xs,
):
    """Bilinearly sample wrapped UVs only at the selected `(ys, xs)` pixel coordinates."""
    src_c = np.ascontiguousarray(src_rgba)
    count = len(ys)
    if count <= 0:
        return np.empty((0, src_c.shape[-1]), dtype=np.float32)
    if count >= 4096 and _cv2_module() is not None:
        y0 = int(ys.min())
        y1 = int(ys.max()) + 1
        x0 = int(xs.min())
        x1 = int(xs.max()) + 1
        bw = x1 - x0
        bh = y1 - y0
        if bw * bh <= max(count * 8, 65536):
            warped = _warp_tiled_cv2(np, src_c, out_w, out_h, uv_transform, x0=x0, y0=y0, dst_w=bw, dst_h=bh)
            if warped is not None:
                return np.ascontiguousarray(warped[ys - y0, xs - x0])
    a0, a1, a2, a3, tx, ty = (float(uv_transform[i]) for i in range(6))
    coord_dtype = np.float64 if max(abs(a0), abs(a1), abs(a2), abs(a3), abs(tx), abs(ty)) > 1024.0 else np.float32
    out = np.empty((count, src_c.shape[-1]), dtype=np.float32)
    for start in range(0, count, _SAMPLE_MASK_CHUNK):
        end = min(count, start + _SAMPLE_MASK_CHUNK)
        u = (xs[start:end].astype(coord_dtype) + 0.5) / float(out_w)
        v = (ys[start:end].astype(coord_dtype) + 0.5) / float(out_h)
        lu = (a0 * u + a2 * v + tx) % 1.0
        lv = (a1 * u + a3 * v + ty) % 1.0
        out[start:end] = _sample_uv_grid_np(np, src_c, out_w, out_h, lu, lv)
    return out


def _sample_clamped_rgba_np(np, src_rgba, out_w: int, out_h: int, uv_transform: Sequence[float]):
    """Bilinearly sample clamped [0.005, 0.995] UVs + return (rgba, inside_bool_mask)."""
    a0, a1, a2, a3, tx, ty = (float(uv_transform[i]) for i in range(6))
    coord_dtype = np.float64 if max(abs(a0), abs(a1), abs(a2), abs(a3), abs(tx), abs(ty)) > 1024.0 else np.float32
    src_c = np.ascontiguousarray(src_rgba)
    ux = (np.arange(out_w, dtype=coord_dtype) + 0.5) / float(out_w)
    out = np.empty((out_h, out_w, src_c.shape[-1]), dtype=np.float32)
    inside = np.empty((out_h, out_w), dtype=bool)
    for y0 in range(0, out_h, _SAMPLE_STRIP_ROWS):
        y1 = min(out_h, y0 + _SAMPLE_STRIP_ROWS)
        vy = (np.arange(y0, y1, dtype=coord_dtype) + 0.5) / float(out_h)
        bu = a0 * ux[None, :] + a2 * vy[:, None] + tx
        bv = a1 * ux[None, :] + a3 * vy[:, None] + ty
        inside[y0:y1] = (bu >= 0.005) & (bu <= 0.995) & (bv >= 0.005) & (bv <= 0.995)
        lu = np.clip(bu, 0.005, 0.995)
        lv = np.clip(bv, 0.005, 0.995)
        out[y0:y1] = _sample_uv_grid_np(np, src_c, out_w, y1 - y0, lu, lv)
    return out, inside


def _resize_rgba_np(np, src_rgba, out_w: int, out_h: int):
    sh, sw = src_rgba.shape[:2]
    if sw == out_w and sh == out_h:
        return src_rgba
    cv2 = _cv2_module()
    if cv2 is not None and getattr(src_rgba, "ndim", 0) == 3 and src_rgba.shape[2] in (1, 2, 3, 4):
        src_f32 = (
            src_rgba
            if (src_rgba.dtype == np.float32 and src_rgba.flags["C_CONTIGUOUS"])
            else np.ascontiguousarray(src_rgba, dtype=np.float32)
        )
        interp = cv2.INTER_AREA if (out_w < sw or out_h < sh) else cv2.INTER_LINEAR
        try:
            resized = cv2.resize(src_f32, (out_w, out_h), interpolation=interp)
        except cv2.error:
            resized = None
        if resized is not None:
            if src_rgba.shape[2] == 1 and resized.ndim == 2:
                resized = resized[..., None]
            return resized
    from PIL import Image

    pil = Image.fromarray((np.clip(src_rgba, 0.0, 1.0) * 255.0).round().astype(np.uint8), "RGBA")
    resized = pil.resize((out_w, out_h), Image.Resampling.BILINEAR)
    return np.asarray(resized, dtype=np.float32) / 255.0


def _parameter_index(
    conservation: Mapping[str, Any] | None,
) -> tuple[dict[tuple[str, str, int], list[tuple[str, object]]], dict[tuple[str, str, int], list[tuple[str, object]]]]:
    params = (conservation or {}).get("parameters") or ()
    if not isinstance(params, Sequence) or isinstance(params, (str, bytes)):
        return {}, {}
    extra: dict[tuple[str, str, int], list[tuple[str, object]]] = {}
    for parameter in params:
        if not isinstance(parameter, Mapping):
            continue
        name = str(parameter.get("parameter_name", "") or "")
        key_name = name.casefold().lstrip("_")
        if key_name in {"hairflag", "hairdyeingcolor", "hairinnercolor", "hairdyeingproperty"}:
            pkey = (
                str(parameter.get("component_scope_id", "") or ""),
                str(parameter.get("owner_wrapper_item_id", "") or ""),
                _resolve_int(parameter.get("material_wrapper_index"), -1),
            )
            value = parameter.get("integer_value")
            if value is None:
                value = parameter.get("value", "")
            extra.setdefault(pkey, []).append((name, value))
    try:
        from cdmw.services.mesh_rust_preview_package import _preview_core_layer_parameter_index

        return _preview_core_layer_parameter_index(params), extra
    except Exception:  # noqa: BLE001
        return {}, extra


def _detail_mask_from_params(parameters: Sequence[tuple[str, object]], package_dir: Path | None, param: str = "detailmasktexture") -> Path | None:
    target = param.casefold().lstrip("_")
    for name, value in parameters:
        if str(name).casefold().lstrip("_") == target:
            src = value.get("source") if isinstance(value, Mapping) else value
            resolved = _resolve_pkg_path(src, package_dir)
            if resolved is not None:
                return resolved
    return None


def _file_sig(path: Path | None) -> list[Any] | None:
    if path is None:
        return None
    try:
        st = path.stat()
        return [str(path), int(st.st_size), int(st.st_mtime_ns)]
    except OSError:
        return [str(path), 0, 0]


def _extract_presentation_extras(batch: Mapping[str, Any]) -> dict[str, Any]:
    extras: dict[str, Any] = {}
    emi_color = batch.get("emissive_color")
    emi_intensity = _finite_float(batch.get("emissive_intensity"), 0.0)
    if (
        isinstance(emi_color, (list, tuple))
        and len(emi_color) >= 3
        and emi_intensity > 0.0
    ):
        rgb = [_clamp01(emi_color[i], 0.0) for i in range(3)]
        if any(c > 0.0 for c in rgb):
            extras["emissive_factor"] = rgb
            if emi_intensity > 1.0:
                extras["emissive_strength"] = float(emi_intensity)
    if batch.get("metalness_hint_present"):
        extras["metallic_factor"] = _clamp01(batch.get("metalness"), 0.0)
    if batch.get("roughness_hint_present"):
        extras["roughness_factor"] = max(0.045, _clamp01(batch.get("roughness"), 0.5))
    return extras


def _uv_transform_for_layer(
    layer: Mapping[str, Any],
    parameters: Sequence[tuple[str, object]],
    channel: str,
    *,
    is_grime: bool,
    is_blend_height: bool = False,
) -> list[float]:
    raw_uv = layer.get("uv_transform")
    if isinstance(raw_uv, (list, tuple)) and len(raw_uv) >= 6:
        vals = [_finite_float(raw_uv[i], IDENTITY_UV_TRANSFORM[i]) for i in range(6)]
        if all(math.isfinite(v) for v in vals):
            return vals
    if is_grime:
        values = {str(name).casefold().lstrip("_"): value for name, value in parameters}
        xform = pac_grime_uv_transform(values.get(f"grimeblendingparameter{channel}"))
        if xform is not None:
            return [float(v) for v in xform]
    elif is_blend_height and parameters:
        return [float(v) for v in pac_blend_height_uv_transform(parameters, channel)]
    elif parameters:
        return [float(v) for v in pac_layer_uv_transform(parameters, channel)]
    return list(IDENTITY_UV_TRANSFORM)


def _layer_tint_for(
    layer: Mapping[str, Any],
    parameters: Sequence[tuple[str, object]],
    channel: str,
    *,
    is_grime: bool,
) -> list[float]:
    raw_tint = layer.get("tint")
    tint = (
        [_clamp01(raw_tint[i], 1.0 if i < 3 else 0.0) for i in range(4)]
        if isinstance(raw_tint, (list, tuple)) and len(raw_tint) >= 4
        else [1.0, 1.0, 1.0, 0.0]
    )
    if parameters:
        values = {str(name).casefold().lstrip("_"): value for name, value in parameters}
        if is_grime:
            parsed = pac_color_bytes(values.get(f"tintcolor{channel}"))
            tint = [float(v) for v in parsed] if parsed is not None else [1.0, 1.0, 1.0, 0.0]
        elif f"dyeingdetaillayercolormask{channel}" not in values:
            tint[3] = 0.0
    return tint


def _response_kind(shader_family: str, shader_rule: str = "") -> str:
    rule = str(shader_rule or "").strip().casefold()
    cleaned = "".join(ch for ch in str(shader_family or "").casefold() if ch.isalnum())
    if rule == "skin" or "skinnedmeshskin" in cleaned or "skinwrinkle" in cleaned:
        return "skin"
    if rule == "hair" or "hair" in cleaned:
        return "hair"
    return "standard"


def _layer_param_key(layer: Mapping[str, Any] | None) -> tuple[str, str, int]:
    if not isinstance(layer, Mapping):
        return ("", "", -1)
    return (
        str(layer.get("component_scope_id") or ""),
        str(layer.get("owner_wrapper_item_id") or ""),
        _resolve_int(layer.get("material_wrapper_index"), -1),
    )


def _resolve_legacy_seeds(
    raw_layers: Sequence[Mapping[str, Any]],
    base_layer: Mapping[str, Any] | None,
    param_idx: Mapping[tuple[str, str, int], list[tuple[str, object]]],
    package_dir: Path | None,
) -> tuple[list[list[float]] | None, Path | None]:
    """Return (3x4 sRGB seeds, _maskTexture Path) for legacy dye families, if active."""
    seeds = [[0.0, 0.0, 0.0, 0.0], [0.0, 0.0, 0.0, 0.0], [0.0, 0.0, 0.0, 0.0]]
    mask_path: Path | None = None
    found_any = False

    # 1. Explicit color_seed rows with _maskTexture (e.g. expanded Rust manifests)
    for layer in raw_layers:
        if str(layer.get("layer_role") or "").strip().casefold() != "color_seed":
            continue
        if str(layer.get("mask_parameter") or "").strip() != "_maskTexture":
            continue
        ch = str(layer.get("mask_channel") or "").strip().casefold()
        slot = _CHANNEL_INDEX.get(ch)
        if slot is None:
            continue
        raw_tint = layer.get("tint")
        if isinstance(raw_tint, (list, tuple)) and len(raw_tint) >= 4:
            rgba = [_clamp01(raw_tint[i], 0.0) for i in range(4)]
            if rgba[3] > 0.0:
                seeds[slot] = rgba
                found_any = True
                if mask_path is None:
                    mask_path = _layer_resource_path(layer, "mask", package_dir)

    # 2. Conservation parameters on the base wrapper (`_dyeingColorMaskR/G/B` + `_maskTexture`)
    if not found_any and base_layer is not None:
        params = param_idx.get(_layer_param_key(base_layer), ())
        if params:
            values = {str(n).casefold().lstrip("_"): v for n, v in params}
            mask_cand = _detail_mask_from_params(params, package_dir, "masktexture")
            if mask_cand is not None:
                for slot, ch in enumerate("rgb"):
                    col = pac_color_bytes(values.get(f"dyeingcolormask{ch}"))
                    if col is not None and col[3] > 0.0:
                        seeds[slot] = [float(col[i]) for i in range(4)]
                        found_any = True
                if found_any:
                    mask_path = mask_cand

    if not found_any or mask_path is None:
        return None, None
    return seeds, mask_path


def _resolve_blend_layer(
    raw_layers: Sequence[Mapping[str, Any]],
    detail_by_slot: Mapping[int, Mapping[str, Any]],
    param_idx: Mapping[tuple[str, str, int], list[tuple[str, object]]],
    package_dir: Path | None,
) -> dict[str, Any] | None:
    """Resolve Ver2 `_detailDiffuseBlend` (the symbol layer), if active."""
    for layer in raw_layers:
        if (
            str(layer.get("layer_role") or "").strip().casefold() == "overlay"
            and str(layer.get("source_parameter") or "").strip() == "_detailDiffuseBlend"
        ):
            diff = _layer_resource_path(layer, "diffuse", package_dir)
            opacity = _clamp01(layer.get("blend_opacity"), 0.0)
            if diff is None or opacity <= 0.0:
                return None
            raw_tint = layer.get("tint")
            tint = (
                [_clamp01(raw_tint[i], 1.0 if i < 3 else 0.0) for i in range(4)]
                if isinstance(raw_tint, (list, tuple)) and len(raw_tint) >= 4
                else [1.0, 1.0, 1.0, 0.0]
            )
            raw_uv = layer.get("uv_transform")
            uv = (
                [_finite_float(raw_uv[i], IDENTITY_UV_TRANSFORM[i]) for i in range(6)]
                if isinstance(raw_uv, (list, tuple)) and len(raw_uv) >= 6
                else list(IDENTITY_UV_TRANSFORM)
            )
            raw_surf = layer.get("blend_surface")
            surf = (
                [_finite_float(raw_surf[i], 0.0) for i in range(3)]
                if isinstance(raw_surf, (list, tuple)) and len(raw_surf) >= 3
                else [0.0, 0.0, 0.0]
            )
            return {
                "diffuse": diff,
                "normal": _layer_resource_path(layer, "normal", package_dir),
                "material": _layer_resource_path(layer, "material", package_dir),
                "tint": tint,
                "uv": uv,
                "opacity": opacity,
                "flags": _resolve_int(layer.get("blend_flags"), 0) & 15,
                "surface": surf,
            }

    for slot in sorted(detail_by_slot):
        layer = detail_by_slot[slot]
        if str(layer.get("mask_parameter") or "").strip() != "_colorBlendingMaskTexture":
            continue
        params = param_idx.get(_layer_param_key(layer), ())
        if not params:
            continue
        values = {str(n).casefold().lstrip("_"): v for n, v in params}
        opacity = (_resolve_int(values.get("dyeingglobalopacity"), 0) >> 24) & 255
        diff = _detail_mask_from_params(params, package_dir, "detaildiffuseblend")
        if not opacity or diff is None:
            continue
        tint = pac_color_bytes(values.get("dyeingdetaillayercolorblend"))
        flags, surface = pac_blend_layer_surface(params)
        return {
            "diffuse": diff,
            "normal": _detail_mask_from_params(params, package_dir, "detailnormalblend"),
            "material": _detail_mask_from_params(params, package_dir, "detailmaterialblend"),
            "tint": [float(v) for v in tint] if tint is not None else [1.0, 1.0, 1.0, 0.0],
            "uv": [float(v) for v in pac_blend_layer_uv_transform(params)],
            "opacity": opacity / 255.0,
            "flags": flags,
            "surface": [float(v) for v in surface],
        }
    return None


def _resolve_overlay_layer(
    raw_layers: Sequence[Mapping[str, Any]],
    detail_by_slot: Mapping[int, Mapping[str, Any]],
    param_idx: Mapping[tuple[str, str, int], list[tuple[str, object]]],
    package_dir: Path | None,
) -> tuple[Path | None, int]:
    """Resolve Ver2 `_overlayColorTexture` path and per-slot luma bitmask (bits 0..2)."""
    for layer in raw_layers:
        if (
            str(layer.get("layer_role") or "").strip().casefold() == "overlay"
            and str(layer.get("source_parameter") or "").strip() == "_overlayColorTexture"
        ):
            diff = _layer_resource_path(layer, "diffuse", package_dir)
            if diff is not None:
                return diff, _resolve_int(layer.get("blend_flags"), 0) & 7

    for slot in sorted(detail_by_slot):
        layer = detail_by_slot[slot]
        if str(layer.get("mask_parameter") or "").strip() != "_colorBlendingMaskTexture":
            continue
        params = param_idx.get(_layer_param_key(layer), ())
        if not params:
            continue
        diff = _detail_mask_from_params(params, package_dir, "overlaycolortexture")
        if diff is None:
            continue
        values = {str(n).casefold().lstrip("_"): v for n, v in params}
        luma_bits = sum(
            1 << bit
            for bit, ch in enumerate("rgb")
            if _resolve_int(values.get(f"dyeingcustompropertymask{ch}"), 0) & 0x10000
        )
        return diff, luma_bits
    return None, 0


def _resolve_eye_inputs(
    base_layer: Mapping[str, Any],
    raw_layers: Sequence[Mapping[str, Any]],
    param_idx: Mapping[tuple[str, str, int], list[tuple[str, object]]],
    package_dir: Path | None,
) -> dict[str, Any] | None:
    iris_layer = None
    pupil_layer = None
    for layer in raw_layers:
        if str(layer.get("layer_role") or "").strip().casefold() != "overlay":
            continue
        src_p = str(layer.get("source_parameter") or "").strip()
        if src_p == "_irisDiffuseTexture" and iris_layer is None:
            iris_layer = layer
        elif src_p == "_pupilTexture" and pupil_layer is None:
            pupil_layer = layer
    if iris_layer is None and pupil_layer is None:
        return None
    params = param_idx.get(_layer_param_key(base_layer), ())
    values = {str(n).casefold().lstrip("_"): v for n, v in params}
    raw_words = base_layer.get("eye_properties")
    if isinstance(raw_words, (list, tuple)) and len(raw_words) >= 2:
        words = [_resolve_int(w, _EYE_PROPERTY_DEFAULTS[i]) & 0xFFFFFFFF for i, w in enumerate(raw_words[:3])]
        if len(words) < 3:
            words.append(_EYE_PROPERTY_DEFAULTS[2])
    else:
        words = []
        for idx, default in enumerate(_EYE_PROPERTY_DEFAULTS):
            word = _resolve_int(values.get(f"eyeproperty{idx}"), -1)
            words.append(word & 0xFFFFFFFF if word >= 0 else default)
    brightness = _clamp01(
        base_layer.get("iris_brightness") if "iris_brightness" in base_layer else values.get("irisbrightness", 0.5),
        0.5,
    )
    iris_diff = _layer_resource_path(iris_layer, "diffuse", package_dir)
    pupil_diff = _layer_resource_path(pupil_layer, "diffuse", package_dir)
    if iris_diff is None and pupil_diff is None:
        return None
    iris_norm = _layer_resource_path(iris_layer, "normal", package_dir) or _detail_mask_from_params(
        params, package_dir, "irisnormaltexture"
    )
    iris_mat = _layer_resource_path(iris_layer, "material", package_dir) or _detail_mask_from_params(
        params, package_dir, "irismaterialtexture"
    )
    return {
        "p0": words[0],
        "p1": words[1],
        "brightness": brightness,
        "iris_diffuse": iris_diff,
        "pupil_diffuse": pupil_diff,
        "iris_normal": iris_norm,
        "iris_material": iris_mat,
    }


def _resolve_hair_dye(
    batch: Mapping[str, Any],
    base_layer: Mapping[str, Any] | None,
    hair_param_idx: Mapping[tuple[str, str, int], list[tuple[str, object]]],
) -> list[float] | None:
    if base_layer is not None:
        params = hair_param_idx.get(_layer_param_key(base_layer), ())
        if params:
            values = {str(n).casefold().lstrip("_"): v for n, v in params}
            flags = _resolve_int(values.get("hairflag"), 0)
            raw_col = values.get("hairinnercolor") if (flags & 0x100) else values.get("hairdyeingcolor")
            parsed = pac_color_bytes(raw_col)
            if parsed is not None and parsed[3] > 1e-5:
                return [float(c) for c in parsed]
    tint = batch.get("texture_tint")
    strength = _clamp01(batch.get("base_tint_strength"), 0.0)
    if isinstance(tint, (list, tuple)) and len(tint) >= 3 and strength > 1e-5:
        return [_clamp01(tint[0], 1.0), _clamp01(tint[1], 1.0), _clamp01(tint[2], 1.0), strength]
    return None


def _eye_uv_grids_np(np, out_w: int, out_h: int, p0_word: int, p1_word: int):
    """Return `(uvp, uvi, uvpu, r)` grids matching `evaluate_eye` (`view_ts = (0,0,1)`)."""
    p0 = _byte4_floats(p0_word)
    p1 = _byte4_floats(p1_word)
    u = (np.arange(out_w, dtype=np.float64) + 0.5) / float(out_w)
    v = (np.arange(out_h, dtype=np.float64) + 0.5) / float(out_h)
    ug, vg = np.meshgrid(u, v)

    sclera_s = 1.0 - p1[3] / 2.0  # 1 - byte3 / 510
    uvp_u = (2.0 * ug - 1.0) * sclera_s + 0.5
    uvp_v = (2.0 * vg - 1.0) * sclera_s + 0.5
    r = np.hypot(2.0 * np.abs(uvp_u) - 1.0, 2.0 * np.abs(uvp_v) - 1.0)

    iris_s = 1.0 - p0[3]
    uvi_u = (2.0 * uvp_u - 1.0) * iris_s + 0.5
    uvi_v = (2.0 * uvp_v - 1.0) * iris_s + 0.5

    pw = np.ones_like(r)
    in_r = r < 0.5
    if np.any(in_r):
        stretch = max(0.0, min(1.0, 2.0 * (p0[1] + 0.05 + abs(p0[2] - p0[1]) * p0[0])))
        pw = np.where(in_r, np.power(np.maximum(2.0 * r, 1e-6), 1.0 - 2.0 * stretch), 1.0)

    if p1[0] > 0.0 and p1[1] > 0.0:
        ax = p1[0] * 2.0
        ay = p1[1] * 2.0
        sx = min(ax, ax + (1.0 - ax) * p1[0])
        sy = min(ay, ay + (1.0 - ay) * p1[0])
        uvpu_u = (uvi_u - 0.5) * sx / np.maximum(pw, 1e-6) + 0.5
        uvpu_v = (uvi_v - 0.5) * sy / np.maximum(pw, 1e-6) + 0.5
    else:
        uvpu_u, uvpu_v = uvi_u, uvi_v

    return (uvp_u % 1.0, uvp_v % 1.0), (uvi_u % 1.0, uvi_v % 1.0), (uvpu_u % 1.0, uvpu_v % 1.0), r


def _save_png_atomic(pil_image, dest: Path, *, compress_level: int = 3) -> None:
    buf = io.BytesIO()
    pil_image.save(buf, format="PNG", compress_level=compress_level)
    atomic_write_bytes(dest, buf.getvalue(), durable=False)


def bake_preview_core_material(
    source: Mapping[str, Any],
    *,
    cache_dir: Path | None = None,
    max_size: int = DEFAULT_LAYER_BAKE_MAX_SIZE,
    _predecoded_color: Mapping[Path, Path] | None = None,
    _predecoded_normal: Mapping[Path, Path] | None = None,
    _decoded_cache: dict[tuple[Path, bool], Any] | None = None,
    _decoded_cache_lock: threading.Lock | None = None,
) -> dict[str, Any]:
    """Composite layered Preview Core materials to cached base-color, ORM & normal PNGs."""

    if not isinstance(source, Mapping):
        return {}
    batch = source.get("batch")
    if not isinstance(batch, Mapping):
        return {}

    result: dict[str, Any] = _extract_presentation_extras(batch)
    pkg_text = str(source.get("package") or "").strip()
    package_dir: Path | None = None
    if pkg_text:
        pkg_path = Path(pkg_text)
        package_dir = pkg_path.parent if (pkg_path.is_file() or pkg_path.suffix.lower() == ".json") else pkg_path

    raw_layers_seq = batch.get("material_layers")
    raw_layers = (
        [layer for layer in raw_layers_seq if isinstance(layer, Mapping)]
        if isinstance(raw_layers_seq, Sequence) and not isinstance(raw_layers_seq, (str, bytes))
        else []
    )

    detail_by_slot: dict[int, Mapping[str, Any]] = {}
    grime_by_slot: dict[int, Mapping[str, Any]] = {}
    base_layer: Mapping[str, Any] | None = None
    for layer in raw_layers:
        role = str(layer.get("layer_role") or "").strip().casefold()
        ch = str(layer.get("mask_channel") or "").strip().casefold()
        if role == "base" and base_layer is None:
            base_layer = layer
        elif role == "detail" and ch in _CHANNEL_INDEX and _CHANNEL_INDEX[ch] not in detail_by_slot:
            detail_by_slot[_CHANNEL_INDEX[ch]] = layer
        elif role == "grime" and ch in _CHANNEL_INDEX and _CHANNEL_INDEX[ch] not in grime_by_slot:
            grime_by_slot[_CHANNEL_INDEX[ch]] = layer

    conservation = source.get("conservation")
    param_idx, hair_param_idx = _parameter_index(conservation if isinstance(conservation, Mapping) else None)

    family = str(
        (base_layer.get("shader_family") if base_layer is not None else "")
        or batch.get("shader_family")
        or ""
    ).strip().casefold()
    shader_rule = str((base_layer.get("shader_rule") if base_layer is not None else "") or "").strip()
    resp_kind = _response_kind(family, shader_rule)

    base_diffuse_path = _layer_resource_path(base_layer, "diffuse", package_dir) or _dds_slot_path(
        batch, "base", package_dir
    )
    base_normal_path = _layer_resource_path(base_layer, "normal", package_dir) or _dds_slot_path(
        batch, "normal", package_dir
    )
    base_material_path = _layer_resource_path(base_layer, "material", package_dir) or _dds_slot_path(
        batch, "material", package_dir
    )
    base_height_path = _layer_resource_path(base_layer, "height", package_dir) or _dds_slot_path(
        batch, "height", package_dir
    )

    eye_inputs = _resolve_eye_inputs(base_layer, raw_layers, param_idx, package_dir) if family == "skinnedmesheye" and base_layer is not None else None
    is_eye = eye_inputs is not None
    is_legacy = (not is_eye) and (family in _LEGACY_DYE_FAMILIES)
    is_blend_height = (not is_eye) and (not is_legacy) and (family in _BLEND_HEIGHT_FAMILIES) and bool(detail_by_slot)

    legacy_seeds, legacy_mask_path = (
        _resolve_legacy_seeds(raw_layers, base_layer, param_idx, package_dir)
        if is_legacy
        else (None, None)
    )

    blend_mask_path: Path | None = None
    for slot in sorted(detail_by_slot):
        blend_mask_path = _layer_resource_path(detail_by_slot[slot], "mask", package_dir)
        if blend_mask_path is not None:
            break
    if blend_mask_path is None:
        blend_mask_path = legacy_mask_path

    if is_legacy and legacy_seeds is not None and legacy_mask_path is not None and blend_mask_path is not None:
        try:
            if legacy_mask_path.resolve() != blend_mask_path.resolve():
                legacy_seeds = None
        except OSError:
            pass

    detail_diffuses = {
        slot: _layer_resource_path(layer, "diffuse", package_dir)
        for slot, layer in detail_by_slot.items()
    }
    has_detail_diffuses = any(path is not None for path in detail_diffuses.values())

    is_ver2 = (
        (not is_eye)
        and (not is_legacy)
        and (not is_blend_height)
        and bool(detail_by_slot)
        and (
            family in _VER2_FAMILIES
            or "ver2" in family
            or any(
                str(l.get("mask_parameter") or "").strip() == "_colorBlendingMaskTexture"
                or str(l.get("shader_family") or "").strip().casefold() in _VER2_FAMILIES
                or "ver2" in str(l.get("shader_family") or "").strip().casefold()
                for l in detail_by_slot.values()
            )
        )
    )
    is_overlay_mode = (not is_eye) and (not is_legacy) and (not is_blend_height) and (not is_ver2) and bool(detail_by_slot)

    hair_dye = _resolve_hair_dye(batch, base_layer, hair_param_idx) if resp_kind == "hair" else None
    needs_skin_hair_orm = resp_kind in {"skin", "hair"} and base_material_path is not None
    needs_hair_bake = resp_kind == "hair" and hair_dye is not None and base_diffuse_path is not None

    if not is_eye and not is_blend_height and not detail_by_slot and legacy_seeds is None and not needs_skin_hair_orm and not needs_hair_bake:
        return result
    if (is_blend_height or is_ver2 or is_overlay_mode) and (blend_mask_path is None or not has_detail_diffuses):
        if not needs_skin_hair_orm and not needs_hair_bake:
            return result
        detail_by_slot = {}
        is_ver2 = is_overlay_mode = is_blend_height = False
    if is_legacy and legacy_seeds is None and (blend_mask_path is None or not has_detail_diffuses):
        if not needs_skin_hair_orm and not needs_hair_bake:
            return result
        detail_by_slot = {}
        is_legacy = False

    raw_base_color = batch.get("base_color")
    base_color_rgb = (
        [_clamp01(raw_base_color[i], 1.0) for i in range(3)]
        if isinstance(raw_base_color, (list, tuple)) and len(raw_base_color) >= 3
        else [1.0, 1.0, 1.0]
    )
    detail_mask_path: Path | None = None

    detail_specs: dict[int, dict[str, Any]] = {}
    grime_specs: dict[int, dict[str, Any]] = {}
    needs_orm_bake = needs_skin_hair_orm
    needs_normal_bake = bool(is_eye and eye_inputs and eye_inputs.get("iris_normal"))
    needs_base_bake = bool(
        is_eye
        or is_blend_height
        or is_ver2
        or is_overlay_mode
        or needs_hair_bake
        or (is_legacy and legacy_seeds is not None and blend_mask_path is not None)
    )

    blend_height_cfg = [0.01, 0.0]
    for slot, layer in sorted(detail_by_slot.items()):
        diff_path = detail_diffuses.get(slot)
        if diff_path is None:
            continue
        ch = "rgb"[slot]
        params = param_idx.get(_layer_param_key(layer), ())
        values = {str(n).casefold(): v for n, v in params} if params else {}
        values_clean = {str(n).casefold().lstrip("_"): v for n, v in params} if params else {}

        blend_flags = _resolve_int(layer.get("blend_flags"), -1)
        if blend_flags < 0:
            blend_flags = ((_resolve_int(values.get("_colorblendingflag"), 0xFFFFFFFF) >> (slot * 4)) & 15) if values else 15

        opacity = layer.get("blend_opacity")
        if opacity is None:
            if values and "_dyeingglobalopacity" in values:
                opacity = ((_resolve_int(values.get("_dyeingglobalopacity"), 0xFFFFFFFF) >> (slot * 8)) & 255) / 255.0
            else:
                opacity = _clamp01(layer.get("weight"), 1.0) if "blend_opacity" not in layer else 1.0
        opacity_f = _clamp01(opacity, 1.0)

        colour_authored = layer.get("colour_authored")
        if colour_authored is None:
            if is_legacy and params and f"detaildiffusemask{ch}" not in values_clean:
                colour_authored = False
            else:
                colour_authored = True
        else:
            colour_authored = bool(colour_authored)

        if is_legacy and colour_authored:
            needs_base_bake = True

        mat_path = _layer_resource_path(layer, "material", package_dir)
        norm_path = _layer_resource_path(layer, "normal", package_dir)
        height_path = _layer_resource_path(layer, "height", package_dir) if is_blend_height else None
        if mat_path is not None and (is_blend_height or (blend_flags & 4)):
            needs_orm_bake = True
        if norm_path is not None and (is_blend_height or (blend_flags & 2)):
            needs_normal_bake = True

        scratch_steps: tuple[float, float] | None = None
        scratch_tint: list[float] | None = None
        if is_ver2:
            raw_sc = layer.get("scratch")
            raw_st = layer.get("scratch_tint")
            if isinstance(raw_sc, (list, tuple)) and len(raw_sc) >= 2:
                scratch_steps = (
                    _resolve_int(raw_sc[0], 127) * 2.0 / 255.0 - 1.0,
                    _resolve_int(raw_sc[1], 127) * 2.0 / 255.0 - 1.0,
                )
            elif params:
                parsed_sc = pac_scratch_bytes(params, ch)
                if parsed_sc is not None:
                    scratch_steps = (parsed_sc[0] * 2.0 / 255.0 - 1.0, parsed_sc[1] * 2.0 / 255.0 - 1.0)
            if isinstance(raw_st, (list, tuple)) and len(raw_st) >= 4:
                scratch_tint = [_clamp01(raw_st[i], 0.0) for i in range(4)]
            elif params and f"scratchtintcolor{ch}" in values_clean:
                parsed_st = pac_color_bytes(values_clean.get(f"scratchtintcolor{ch}"))
                if parsed_st is not None:
                    scratch_tint = [float(v) for v in parsed_st]
            if scratch_steps is not None or scratch_tint is not None:
                dm = _layer_resource_path(layer, "detail_mask", package_dir) or _detail_mask_from_params(
                    params, package_dir, "detailmasktexture"
                )
                if dm is not None:
                    detail_mask_path = detail_mask_path or dm
                    if scratch_steps is not None:
                        needs_orm_bake = True
                else:
                    scratch_steps = None
                    scratch_tint = None

        if is_blend_height:
            raw_bh = layer.get("blend_height")
            if isinstance(raw_bh, (list, tuple)) and len(raw_bh) >= 2:
                blend_height_cfg = [
                    max(0.01, _finite_float(raw_bh[0], 0.01)),
                    max(0.0, _finite_float(raw_bh[1], 0.0)),
                ]
            elif params:
                w_val = _finite_float(values_clean.get("detailscreenspacedisplacementscale"), 0.01)
                b_val = _finite_float(values_clean.get("screenspacedisplacementscale"), 0.0)
                blend_height_cfg = [max(0.01, w_val), max(0.0, b_val)]

        detail_specs[slot] = {
            "diffuse": diff_path,
            "normal": norm_path,
            "material": mat_path,
            "height": height_path,
            "uv": _uv_transform_for_layer(layer, params, ch, is_grime=False, is_blend_height=is_blend_height),
            "tint": _layer_tint_for(layer, params, ch, is_grime=False),
            "opacity": opacity_f,
            "flags": blend_flags,
            "colour_authored": colour_authored,
            "scratch_steps": list(scratch_steps) if scratch_steps is not None else None,
            "scratch_tint": scratch_tint,
        }

    if is_ver2:
        for slot, layer in sorted(grime_by_slot.items()):
            diff_path = _layer_resource_path(layer, "diffuse", package_dir)
            if diff_path is None:
                continue
            ch = "rgb"[slot]
            params = param_idx.get(_layer_param_key(layer), ())
            raw_gb = layer.get("grime_blend")
            if isinstance(raw_gb, (list, tuple)) and len(raw_gb) >= 3:
                grime_blend = (_resolve_int(raw_gb[0], 0), _resolve_int(raw_gb[1], 255), _resolve_int(raw_gb[2], 0))
            elif params:
                grime_blend = pac_grime_blend_bytes(params, ch)
            else:
                grime_blend = None
            if grime_blend is None or grime_blend[2] <= 0:
                continue
            dm = _layer_resource_path(layer, "detail_mask", package_dir)
            if dm is None and params:
                dm = _detail_mask_from_params(params, package_dir, "detailmasktexture")
            if dm is None:
                continue
            detail_mask_path = detail_mask_path or dm
            mat_path = _layer_resource_path(layer, "material", package_dir)
            norm_path = _layer_resource_path(layer, "normal", package_dir)
            if mat_path is not None:
                needs_orm_bake = True
            if norm_path is not None:
                needs_normal_bake = True
            grime_specs[slot] = {
                "diffuse": diff_path,
                "normal": norm_path,
                "material": mat_path,
                "uv": _uv_transform_for_layer(layer, params, ch, is_grime=True),
                "tint": _layer_tint_for(layer, params, ch, is_grime=True),
                "ramp": [grime_blend[0] / 255.0, grime_blend[1] / 255.0, grime_blend[2] * 2.0 / 255.0],
            }

    overlay_path, overlay_luma_bits = (
        _resolve_overlay_layer(raw_layers, detail_by_slot, param_idx, package_dir) if is_ver2 else (None, 0)
    )
    blend_symbol = (
        _resolve_blend_layer(raw_layers, detail_by_slot, param_idx, package_dir) if is_ver2 else None
    )
    if blend_symbol is not None:
        if blend_symbol.get("material") is not None or abs(blend_symbol["surface"][0]) > 1e-5 or abs(blend_symbol["surface"][1]) > 1e-5:
            needs_orm_bake = True
        if blend_symbol.get("normal") is not None and (blend_symbol["flags"] & 2):
            needs_normal_bake = True

    if is_eye and eye_inputs and eye_inputs.get("iris_material") is not None and (eye_inputs["p1"] >> 16) & 255:
        needs_orm_bake = True

    if not needs_base_bake and not needs_orm_bake and not needs_normal_bake:
        return result

    target_cache = cache_dir
    if target_cache is None:
        if package_dir is not None and package_dir.is_dir():
            target_cache = package_dir / "baked_layers"
        else:
            target_cache = Path(tempfile.gettempdir()) / "cdmw_baked_layers"
    target_cache.mkdir(parents=True, exist_ok=True)

    mode_tag = (
        "eye"
        if is_eye
        else "blend_height"
        if is_blend_height
        else "legacy"
        if is_legacy
        else "ver2"
        if is_ver2
        else "overlay"
        if is_overlay_mode
        else "hair_skin"
    )
    sig_payload: dict[str, Any] = {
        "v": 4,
        "mode": mode_tag,
        "resp_kind": resp_kind,
        "max_size": int(max_size),
        "base_color": base_color_rgb,
        "mask": _file_sig(blend_mask_path),
        "base_diffuse": _file_sig(base_diffuse_path),
        "base_normal": _file_sig(base_normal_path),
        "base_material": _file_sig(base_material_path),
        "base_height": _file_sig(base_height_path) if is_blend_height else None,
        "detail_mask": _file_sig(detail_mask_path),
        "legacy_seeds": legacy_seeds,
        "hair_dye": hair_dye,
        "overlay": [_file_sig(overlay_path), overlay_luma_bits] if overlay_path is not None else None,
        "blend_symbol": (
            {
                "diffuse": _file_sig(blend_symbol["diffuse"]),
                "normal": _file_sig(blend_symbol.get("normal")),
                "material": _file_sig(blend_symbol.get("material")),
                "tint": blend_symbol["tint"],
                "uv": blend_symbol["uv"],
                "opacity": blend_symbol["opacity"],
                "flags": blend_symbol["flags"],
                "surface": blend_symbol["surface"],
            }
            if blend_symbol is not None
            else None
        ),
        "blend_height_cfg": blend_height_cfg if is_blend_height else None,
        "eye": (
            {
                "p0": eye_inputs["p0"],
                "p1": eye_inputs["p1"],
                "brightness": eye_inputs["brightness"],
                "iris_diffuse": _file_sig(eye_inputs.get("iris_diffuse")),
                "pupil_diffuse": _file_sig(eye_inputs.get("pupil_diffuse")),
                "iris_normal": _file_sig(eye_inputs.get("iris_normal")),
                "iris_material": _file_sig(eye_inputs.get("iris_material")),
            }
            if eye_inputs is not None
            else None
        ),
        "details": {
            slot: {
                "diffuse": _file_sig(spec["diffuse"]),
                "normal": _file_sig(spec.get("normal")) if needs_normal_bake else None,
                "material": _file_sig(spec.get("material")) if needs_orm_bake else None,
                "height": _file_sig(spec.get("height")) if is_blend_height else None,
                "uv": spec["uv"],
                "tint": spec["tint"],
                "opacity": spec["opacity"],
                "flags": spec["flags"],
                "colour_authored": spec["colour_authored"],
                "scratch_steps": spec["scratch_steps"],
                "scratch_tint": spec["scratch_tint"],
            }
            for slot, spec in detail_specs.items()
        },
        "grime": {
            slot: {
                "diffuse": _file_sig(spec["diffuse"]),
                "normal": _file_sig(spec.get("normal")) if needs_normal_bake else None,
                "material": _file_sig(spec.get("material")) if needs_orm_bake else None,
                "uv": spec["uv"],
                "tint": spec["tint"],
                "ramp": spec["ramp"],
            }
            for slot, spec in grime_specs.items()
        },
    }
    cache_key = hashlib.sha256(
        json.dumps(sig_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:24]
    out_base = target_cache / f"{cache_key}_base.png"
    out_orm = target_cache / f"{cache_key}_orm.png"
    out_normal = target_cache / f"{cache_key}_normal.png"

    if (
        (not needs_base_bake or out_base.is_file())
        and (not needs_orm_bake or out_orm.is_file())
        and (not needs_normal_bake or out_normal.is_file())
    ):
        if needs_base_bake and out_base.is_file():
            result["base_path"] = str(out_base)
        if needs_orm_bake and out_orm.is_file():
            result["metallic_roughness_path"] = str(out_orm)
        if needs_normal_bake and out_normal.is_file():
            result["normal_path"] = str(out_normal)
        return result

    import numpy as np
    from PIL import Image

    needed_color_dds: list[Path] = []
    needed_normal_dds: list[Path] = []
    for p in (blend_mask_path, base_diffuse_path, detail_mask_path, base_height_path, overlay_path):
        if p is not None:
            needed_color_dds.append(p)
    if needs_orm_bake and base_material_path is not None:
        needed_color_dds.append(base_material_path)
    if needs_normal_bake and base_normal_path is not None:
        needed_normal_dds.append(base_normal_path)
    if blend_symbol is not None:
        needed_color_dds.append(blend_symbol["diffuse"])
        if blend_symbol.get("material") is not None:
            needed_color_dds.append(blend_symbol["material"])
        if needs_normal_bake and blend_symbol.get("normal") is not None:
            needed_normal_dds.append(blend_symbol["normal"])
    if eye_inputs is not None:
        for role in ("iris_diffuse", "pupil_diffuse", "iris_material"):
            if eye_inputs.get(role) is not None:
                needed_color_dds.append(eye_inputs[role])
        if needs_normal_bake and eye_inputs.get("iris_normal") is not None:
            needed_normal_dds.append(eye_inputs["iris_normal"])
    for spec in detail_specs.values():
        needed_color_dds.append(spec["diffuse"])
        if needs_orm_bake and spec.get("material") is not None:
            needed_color_dds.append(spec["material"])
        if spec.get("height") is not None:
            needed_color_dds.append(spec["height"])
        if needs_normal_bake and spec.get("normal") is not None:
            needed_normal_dds.append(spec["normal"])
    for gspec in grime_specs.values():
        needed_color_dds.append(gspec["diffuse"])
        if needs_orm_bake and gspec.get("material") is not None:
            needed_color_dds.append(gspec["material"])
        if needs_normal_bake and gspec.get("normal") is not None:
            needed_normal_dds.append(gspec["normal"])

    dds_png_cache = target_cache / "_dds_png"
    predecoded_color = dict(_predecoded_color or {})
    missing_color_dds = [p for p in needed_color_dds if p.expanduser().resolve() not in predecoded_color]
    if missing_color_dds:
        predecoded_color.update(_predecode_dds_batch(missing_color_dds, dds_png_cache, is_normal=False))
    predecoded_normal = dict(_predecoded_normal or {})
    missing_normal_dds = [p for p in needed_normal_dds if p.expanduser().resolve() not in predecoded_normal]
    if missing_normal_dds:
        predecoded_normal.update(_predecode_dds_batch(missing_normal_dds, dds_png_cache, is_normal=True))

    decoded_cache: dict[tuple[Path, bool], Any] = _decoded_cache if _decoded_cache is not None else {}

    def _color_arr(p: Path):
        return _decode_rgba_cached(
            p, decoded_cache, predecoded_color, is_normal=False, cache_lock=_decoded_cache_lock
        )

    def _normal_arr(p: Path):
        return _decode_rgba_cached(
            p, decoded_cache, predecoded_normal, is_normal=True, cache_lock=_decoded_cache_lock
        )

    # Determine full natural resolution across all 1:1 UV0 canvases and active tiled layers.
    primary_dims: list[tuple[int, int]] = []
    mask_rgba = _color_arr(blend_mask_path) if blend_mask_path is not None else None
    if mask_rgba is not None:
        primary_dims.append((mask_rgba.shape[1], mask_rgba.shape[0]))
    base_diff_src = _color_arr(base_diffuse_path) if base_diffuse_path is not None else None
    if base_diff_src is not None:
        primary_dims.append((base_diff_src.shape[1], base_diff_src.shape[0]))
    base_mat_src = _color_arr(base_material_path) if (needs_orm_bake and base_material_path is not None) else None
    if base_mat_src is not None:
        primary_dims.append((base_mat_src.shape[1], base_mat_src.shape[0]))
    else:
        dims = _image_dimensions(base_material_path, predecoded_color)
        if dims is not None:
            primary_dims.append(dims)
    for p, predec in (
        (base_normal_path, predecoded_normal),
        (base_height_path if is_blend_height else None, predecoded_color),
        (overlay_path, predecoded_color),
        (detail_mask_path, predecoded_color),
    ):
        dims = _image_dimensions(p, predec)
        if dims is not None:
            primary_dims.append(dims)
    if is_eye and eye_inputs is not None:
        for role in ("iris_diffuse", "pupil_diffuse"):
            dims = _image_dimensions(eye_inputs.get(role), predecoded_color)
            if dims is not None:
                primary_dims.append(dims)
    if not primary_dims:
        primary_dims.append((256, 256))

    nat_w = max(w for w, _h in primary_dims)
    nat_h = max(h for _w, h in primary_dims)
    scale = min(1.0, float(max_size) / float(max(nat_w, nat_h, 1))) if max_size > 0 else 1.0
    out_w = max(1, int(round(nat_w * scale)))
    out_h = max(1, int(round(nat_h * scale)))

    active_detail_slots: set[int] = set(detail_specs)
    if mask_rgba is not None:
        nr, ng, nb = mask_rgba[..., 0], mask_rgba[..., 1], mask_rgba[..., 2]
        if is_ver2:
            n_sum = nr + ng + nb
            n_inv = np.where(n_sum >= 1e-5, 1.0 / np.maximum(n_sum, 1e-5), 0.0)
            nmr = np.where(n_sum >= 1e-5, nr * n_inv, 1.0)
            nmg = np.where(n_sum >= 1e-5, ng * n_inv, 0.0)
            nmb = np.where(n_sum >= 1e-5, nb * n_inv, 0.0)
            native_slot = np.where((nmr >= nmg) & (nmr >= nmb), 0, np.where(nmg >= nmb, 1, 2))
            active_detail_slots = {
                slot
                for slot in detail_specs
                if bool(np.any(native_slot == slot))
                or (needs_orm_bake and slot > 0 and bool(np.any(mask_rgba[..., slot] > 1e-5)))
            }
        elif is_legacy:
            native_slot = np.where((nr >= ng) & (nr >= nb), 0, np.where(ng >= nb, 1, 2))
            active_detail_slots = {
                slot
                for slot, spec in detail_specs.items()
                if (spec["colour_authored"] and bool(np.any(native_slot == slot)))
                or ((needs_normal_bake or needs_orm_bake) and bool(np.any(mask_rgba[..., slot] > 1e-5)))
            }
        else:
            active_detail_slots = {
                slot
                for slot in detail_specs
                if bool(np.any(mask_rgba[..., slot] > 1e-5))
            }

    def _raise_for_uv_source(
        path: Path | None,
        uv_transform: Sequence[float],
        predecoded: Mapping[Path, Path] | None,
    ) -> None:
        nonlocal out_w, out_h
        dims = _image_dimensions(path, predecoded)
        if dims is None:
            return
        sw, sh = dims
        a0, a1, a2, a3 = (float(uv_transform[i]) for i in range(4))
        req_w = max(1, int(math.ceil(math.hypot(a0 * sw, a1 * sh))))
        req_h = max(1, int(math.ceil(math.hypot(a2 * sw, a3 * sh))))
        if max_size > 0:
            req_w = min(req_w, int(max_size))
            req_h = min(req_h, int(max_size))
        out_w = max(out_w, req_w)
        out_h = max(out_h, req_h)

    for slot in sorted(active_detail_slots):
        spec = detail_specs.get(slot)
        if spec is None or float(spec["opacity"]) <= 0.0:
            continue
        if spec["colour_authored"] and (not is_overlay_mode or bool(spec["flags"] & 1)):
            _raise_for_uv_source(spec["diffuse"], spec["uv"], predecoded_color)
        if needs_normal_bake and spec.get("normal") is not None and (is_blend_height or bool(spec["flags"] & 2)):
            _raise_for_uv_source(spec["normal"], spec["uv"], predecoded_normal)
        if needs_orm_bake and spec.get("material") is not None and (is_blend_height or bool(spec["flags"] & 4)):
            _raise_for_uv_source(spec["material"], spec["uv"], predecoded_color)

    if blend_symbol is not None and float(blend_symbol["opacity"]) > 0.0:
        _raise_for_uv_source(blend_symbol["diffuse"], blend_symbol["uv"], predecoded_color)
        if needs_normal_bake and (blend_symbol["flags"] & 2):
            _raise_for_uv_source(blend_symbol.get("normal"), blend_symbol["uv"], predecoded_normal)

    mask_resized = (
        _resize_rgba_np(np, mask_rgba, out_w, out_h)
        if mask_rgba is not None
        else np.zeros((out_h, out_w, 4), dtype=np.float32)
    )
    raw_mask = mask_resized[..., :3]

    base_canvas_rgba = _resize_rgba_np(np, base_diff_src, out_w, out_h) if base_diff_src is not None else None
    base_lin = (
        _srgb_to_linear_np(np, base_canvas_rgba[..., :3])
        if base_canvas_rgba is not None
        else np.ones((out_h, out_w, 3), dtype=np.float32)
    )

    default_roughness = _clamp01(batch.get("roughness"), 0.66) if batch.get("roughness_hint_present") else 0.66
    default_metalness = _clamp01(batch.get("metalness"), 0.0) if batch.get("metalness_hint_present") else 0.0
    base_sp_rgba = _resize_rgba_np(np, base_mat_src, out_w, out_h) if base_mat_src is not None else None
    if base_sp_rgba is None:
        base_sp_rgba = np.broadcast_to(
            np.array([1.0, default_roughness, default_metalness, 1.0], dtype=np.float32),
            (out_h, out_w, 4),
        ).copy()

    base_normal_ts = None
    if needs_normal_bake:
        if base_normal_path is not None:
            bn_rgba = _resize_rgba_np(np, _normal_arr(base_normal_path), out_w, out_h)
            base_normal_ts = _unpack_normal_np(np, bn_rgba)
        else:
            base_normal_ts = np.broadcast_to(np.array([0.0, 0.0, 1.0], dtype=np.float32), (out_h, out_w, 3)).copy()

    albedo_lin = base_lin.copy()
    resp_r = base_sp_rgba[..., 0].copy() if resp_kind == "skin" else np.ones((out_h, out_w), dtype=np.float32)
    resp_gb = base_sp_rgba[..., 1:3].copy() if needs_orm_bake else None
    out_normal_ts = base_normal_ts.copy() if base_normal_ts is not None else None

    if is_eye and eye_inputs is not None:
        uvp, uvi, uvpu, _r = _eye_uv_grids_np(np, out_w, out_h, eye_inputs["p0"], eye_inputs["p1"])
        sclera_rgba = (
            _sample_uv_grid_np(np, base_diff_src, out_w, out_h, uvp[0], uvp[1])
            if base_diff_src is not None
            else np.ones((out_h, out_w, 4), dtype=np.float32)
        )
        albedo_lin = _srgb_to_linear_np(np, sclera_rgba[..., :3])
        iris_alpha = np.zeros((out_h, out_w, 1), dtype=np.float32)
        if eye_inputs.get("iris_diffuse") is not None:
            iris_src = _color_arr(eye_inputs["iris_diffuse"])
            iris_rgba = _sample_uv_grid_np(np, iris_src, out_w, out_h, uvi[0], uvi[1])
            iris_alpha = np.clip(iris_rgba[..., 3:4], 0.0, 1.0)
            albedo_lin = albedo_lin * (1.0 - iris_alpha) + _srgb_to_linear_np(np, iris_rgba[..., :3]) * iris_alpha
        if eye_inputs.get("pupil_diffuse") is not None:
            pupil_src = _color_arr(eye_inputs["pupil_diffuse"])
            pupil_rgba = _sample_uv_grid_np(np, pupil_src, out_w, out_h, uvpu[0], uvpu[1])
            pa = np.clip(pupil_rgba[..., 3:4], 0.0, 1.0)
            albedo_lin = albedo_lin * (1.0 - pa) + _srgb_to_linear_np(np, pupil_rgba[..., :3]) * pa
        albedo_lin = np.minimum(albedo_lin * (eye_inputs["brightness"] * 2.0), 1.0)
        if needs_orm_bake and resp_gb is not None and eye_inputs.get("iris_material") is not None:
            iris_sp = _sample_uv_grid_np(np, _color_arr(eye_inputs["iris_material"]), out_w, out_h, uvpu[0], uvpu[1])
            sclera_sp = _sample_uv_grid_np(np, base_mat_src, out_w, out_h, uvpu[0], uvpu[1]) if base_mat_src is not None else base_sp_rgba
            ia = iris_alpha[..., 0]
            resp_gb[..., 0] = np.maximum(sclera_sp[..., 1] * (1.0 - ia) + iris_sp[..., 1] * ia, 0.08)
            resp_gb[..., 1] = 0.0
        if out_normal_ts is not None and eye_inputs.get("iris_normal") is not None:
            iris_n_rgba = _sample_uv_grid_np(np, _normal_arr(eye_inputs["iris_normal"]), out_w, out_h, uvpu[0], uvpu[1])
            iris_n = _unpack_normal_np(np, iris_n_rgba)
            out_normal_ts = _safe_normalize_np(np, out_normal_ts * (1.0 - iris_alpha) + iris_n * iris_alpha)

    elif is_legacy:
        if legacy_seeds is not None:
            albedo_lin = _legacy_dye_np(np, base_lin, mask_resized, legacy_seeds)
        else:
            albedo_lin = base_lin.copy()

        # One detail layer per pixel: argmax(mask.r, mask.g, mask.b), matching WGSL & Rust.
        slot_idx = np.where(
            (raw_mask[..., 0] >= raw_mask[..., 1]) & (raw_mask[..., 0] >= raw_mask[..., 2]),
            0,
            np.where(raw_mask[..., 1] >= raw_mask[..., 2], 1, 2),
        )
        for slot, spec in detail_specs.items():
            if spec["colour_authored"]:
                diff_src = _color_arr(spec["diffuse"])
                sampled = _sample_tiled_rgba_np(np, diff_src, out_w, out_h, spec["uv"])
                col_lin = _apply_layer_tint_np(np, _srgb_to_linear_np(np, sampled[..., :3]), spec["tint"])
                amount = np.clip(sampled[..., 3] * spec["opacity"], 0.0, 1.0)
                mask_sel = (slot_idx == slot).astype(np.float32) * amount
                w3 = mask_sel[..., None]
                albedo_lin = albedo_lin * (1.0 - w3) + col_lin * w3
            if out_normal_ts is not None and spec.get("normal") is not None and (spec["flags"] & 2):
                norm_src = _normal_arr(spec["normal"])
                norm_sampled = _sample_tiled_rgba_np(np, norm_src, out_w, out_h, spec["uv"])
                ln = _rotate_layer_normal_np(np, _unpack_normal_np(np, norm_sampled), spec["uv"])
                w_n = np.clip(raw_mask[..., slot] * spec["opacity"], 0.0, 1.0)[..., None]
                neutral = np.array([0.0, 0.0, 1.0], dtype=np.float32)
                detail_n = _safe_normalize_np(np, neutral * (1.0 - w_n) + ln * w_n)
                out_normal_ts = _layer_rnm_np(np, out_normal_ts, detail_n)
            if resp_gb is not None and spec.get("material") is not None and (spec["flags"] & 4):
                mat_src = _color_arr(spec["material"])
                mat_sampled = _sample_tiled_rgba_np(np, mat_src, out_w, out_h, spec["uv"])
                w_m = np.clip(raw_mask[..., slot] * spec["opacity"], 0.0, 1.0)[..., None]
                resp_gb = resp_gb * (1.0 - w_m) + mat_sampled[..., 1:3] * w_m

    elif is_blend_height:
        width_bh = max(blend_height_cfg[0], 0.01)
        base_scale_bh = max(blend_height_cfg[1], 0.0)
        hb = (
            _resize_rgba_np(np, _color_arr(base_height_path), out_w, out_h)[..., 0] * base_scale_bh
            if base_height_path is not None
            else np.zeros((out_h, out_w), dtype=np.float32)
        )
        layer_colors_bh: list[Any] = [np.zeros((out_h, out_w, 3), dtype=np.float32) for _ in range(3)]
        layer_resps_bh: list[Any] = [base_sp_rgba[..., 1:3].copy() for _ in range(3)]
        layer_norms_bh: list[Any] = [
            base_normal_ts.copy() if base_normal_ts is not None else None for _ in range(3)
        ]
        heights = [np.zeros((out_h, out_w), dtype=np.float32) for _ in range(3)]
        for slot, spec in detail_specs.items():
            diff_src = _color_arr(spec["diffuse"])
            sampled = _sample_tiled_rgba_np(np, diff_src, out_w, out_h, spec["uv"])
            layer_colors_bh[slot] = _srgb_to_linear_np(np, sampled[..., :3])
            if spec.get("material") is not None:
                mat_sampled = _sample_tiled_rgba_np(np, _color_arr(spec["material"]), out_w, out_h, spec["uv"])
                layer_resps_bh[slot] = mat_sampled[..., 1:3]
            if out_normal_ts is not None and spec.get("normal") is not None:
                norm_sampled = _sample_tiled_rgba_np(np, _normal_arr(spec["normal"]), out_w, out_h, spec["uv"])
                layer_norms_bh[slot] = _rotate_layer_normal_np(np, _unpack_normal_np(np, norm_sampled), spec["uv"])
            if spec.get("height") is not None:
                h_sampled = _sample_tiled_rgba_np(np, _color_arr(spec["height"]), out_w, out_h, spec["uv"])
                heights[slot] = h_sampled[..., 0] * raw_mask[..., slot] * spec["opacity"]

        h0, h1, h2 = heights[0], heights[1], heights[2]
        first = np.where(h0 < h1, 1, 0)
        hv1 = np.where(h0 < h1, h1, h0)
        top = np.where(hv1 < h2, 2, first)
        ht = np.where(hv1 < h2, h2, hv1)
        second = np.where(hv1 < h2, first, 0)
        hs = np.where(hv1 < h2, hv1, h0)

        def _pick3(arrs, idx):
            return np.where(idx[..., None] == 0, arrs[0], np.where(idx[..., None] == 1, arrs[1], arrs[2]))

        def _pick2(arrs, idx):
            return np.where(idx[..., None] == 0, arrs[0], np.where(idx[..., None] == 1, arrs[1], arrs[2]))

        cut_s = np.maximum(0.0, np.maximum(ht, hs) - width_bh)
        a_t = np.maximum(ht - cut_s, 0.0)
        a_s = np.maximum(hs - cut_s, 0.0)
        t_mix = np.where(hs > 0.0, np.clip(2.0 * a_s / np.maximum(1e-6, a_t + a_s), 0.0, 1.0), 0.0)[..., None]

        top_c = _pick3(layer_colors_bh, top)
        sec_c = _pick3(layer_colors_bh, second)
        layer_col = top_c * (1.0 - t_mix) + sec_c * t_mix

        cut_b = np.maximum(0.0, np.maximum(hb, ht) - width_bh)
        wb = np.maximum(hb - cut_b, 0.0)
        wl = np.maximum(ht - cut_b, 0.0)
        den = np.maximum(1e-6, wb + wl)
        has_ht = (ht > 0.0)[..., None]
        albedo_lin = np.where(has_ht, (wb[..., None] * base_lin + wl[..., None] * layer_col) / den[..., None], base_lin)

        if resp_gb is not None:
            layer_gb = _pick2(layer_resps_bh, top) * (1.0 - t_mix) + _pick2(layer_resps_bh, second) * t_mix
            resp_gb = np.where(has_ht, (wb[..., None] * resp_gb + wl[..., None] * layer_gb) / den[..., None], resp_gb)
        if out_normal_ts is not None:
            layer_norm_mix = _safe_normalize_np(
                np,
                _pick3(layer_norms_bh, top) * (1.0 - t_mix) + _pick3(layer_norms_bh, second) * t_mix,
            )
            out_normal_ts = np.where(
                has_ht,
                _safe_normalize_np(np, (wb[..., None] * out_normal_ts + wl[..., None] * layer_norm_mix) / den[..., None]),
                out_normal_ts,
            )

    elif is_ver2:
        r, g, b = raw_mask[..., 0], raw_mask[..., 1], raw_mask[..., 2]
        mask_sum = r + g + b
        inv_sum = np.where(mask_sum >= 1e-5, 1.0 / np.maximum(mask_sum, 1e-5), 0.0)
        mr = np.where(mask_sum >= 1e-5, r * inv_sum, 1.0)
        mg = np.where(mask_sum >= 1e-5, g * inv_sum, 0.0)
        mb = np.where(mask_sum >= 1e-5, b * inv_sum, 0.0)
        norm_mask = (mr, mg, mb)
        slot_idx = np.where((mr >= mg) & (mr >= mb), 0, np.where(mg >= mb, 1, 2))

        for slot, spec in detail_specs.items():
            ys, xs = np.nonzero(slot_idx == slot)
            if not len(ys):
                continue
            diff_src = _color_arr(spec["diffuse"])
            sampled = _sample_tiled_masked_rgba_np(np, diff_src, out_w, out_h, spec["uv"], ys, xs)
            col_lin = _srgb_to_linear_np(np, sampled[:, :3])
            albedo_lin[ys, xs] = _apply_layer_tint_np(np, col_lin, spec["tint"])
            if out_normal_ts is not None and spec.get("normal") is not None and (spec["flags"] & 2):
                alpha_w = np.clip(sampled[:, 3], 0.0, 1.0) if (spec["flags"] & 1) else 1.0
                nw = spec["opacity"] * alpha_w * np.where(np.clip(raw_mask[ys, xs, slot], 0.0, 1.0) > 0.0, 1.0, 0.0)
                nw_mask = nw > 1e-5
                if np.any(nw_mask):
                    nys, nxs = ys[nw_mask], xs[nw_mask]
                    norm_src = np.ascontiguousarray(_normal_arr(spec["normal"])[..., :3])
                    norm_sampled = _sample_tiled_masked_rgba_np(np, norm_src, out_w, out_h, spec["uv"], nys, nxs)
                    ln = _rotate_layer_normal_np(np, _unpack_normal_np(np, norm_sampled), spec["uv"])
                    bn = base_normal_ts[nys, nxs]
                    layered_n = _ver2_layer_normal_np(np, bn, ln)
                    nw3 = nw[nw_mask, None].astype(np.float32)
                    out_normal_ts[nys, nxs] = _safe_normalize_np(np, bn * (1.0 - nw3) + layered_n * nw3)

        if resp_gb is not None:
            slot_ops: dict[int, float] = {}
            for slot in (1, 2):
                if slot in detail_specs:
                    spec_s = detail_specs[slot]
                    slot_ops[slot] = float(spec_s["opacity"]) if (spec_s["flags"] & 4) else 0.0
                else:
                    slot_ops[slot] = 1.0
            w1 = np.clip(np.clip(g, 0.0, 1.0) * slot_ops[1], 0.0, 1.0) if slot_ops[1] > 0.0 else None
            w2 = np.clip(np.clip(b, 0.0, 1.0) * slot_ops[2], 0.0, 1.0) if slot_ops[2] > 0.0 else None

            if 0 in detail_specs:
                spec0 = detail_specs[0]
                op0 = float(spec0["opacity"])
                if spec0.get("material") is not None and (spec0["flags"] & 4) and op0 > 0.0:
                    need0 = np.ones((out_h, out_w), dtype=bool)
                    if w1 is not None:
                        need0 &= w1 < 1.0
                    if w2 is not None:
                        need0 &= w2 < 1.0
                    mat0_gb = np.ascontiguousarray(_color_arr(spec0["material"])[..., 1:3])
                    if bool(np.all(need0)):
                        resp = _sample_tiled_rgba_np(np, mat0_gb, out_w, out_h, spec0["uv"]) * np.float32(op0)
                    else:
                        resp = np.zeros((out_h, out_w, 2), dtype=np.float32)
                        y0s, x0s = np.nonzero(need0)
                        if len(y0s):
                            resp[y0s, x0s] = _sample_tiled_masked_rgba_np(
                                np, mat0_gb, out_w, out_h, spec0["uv"], y0s, x0s
                            ) * np.float32(op0)
                elif (spec0["flags"] & 4) and op0 > 0.0:
                    resp = base_sp_rgba[..., 1:3] * np.float32(op0)
                else:
                    resp = np.zeros((out_h, out_w, 2), dtype=np.float32)
            else:
                resp = base_sp_rgba[..., 1:3].copy()

            for slot, w_ch in ((1, w1), (2, w2)):
                if w_ch is None:
                    continue
                active = w_ch > 1e-5
                if slot == 1 and w2 is not None:
                    active &= w2 < 1.0
                wys, wxs = np.nonzero(active)
                if not len(wys):
                    continue
                spec_s = detail_specs.get(slot)
                w_val = w_ch[wys, wxs, None].astype(np.float32)
                if spec_s is not None and spec_s.get("material") is not None and (spec_s["flags"] & 4):
                    mat_gb = np.ascontiguousarray(_color_arr(spec_s["material"])[..., 1:3])
                    layer_resp = _sample_tiled_masked_rgba_np(
                        np, mat_gb, out_w, out_h, spec_s["uv"], wys, wxs
                    )
                else:
                    layer_resp = base_sp_rgba[wys, wxs, 1:3]
                resp[wys, wxs] = resp[wys, wxs] * (1.0 - w_val) + layer_resp * w_val
            resp_gb = resp

        dm_rgba = (
            _resize_rgba_np(np, _color_arr(detail_mask_path), out_w, out_h)
            if detail_mask_path is not None
            else None
        )
        if dm_rgba is not None and grime_specs:
            dg = dm_rgba[..., 1]
            for slot, gspec in grime_specs.items():
                low, high, intensity = gspec["ramp"]
                high = min(max(high, low + 0.005), 1.0)
                t = np.clip((dg - low) / max(high - low, 1e-5), 0.0, 1.0)
                w = np.clip(t * t * (3.0 - 2.0 * t) * intensity, 0.0, 1.0)
                w = w * (norm_mask[slot] > 1e-5) * (slot_idx == slot)
                gys, gxs = np.nonzero(w > 1e-4)
                if not len(gys):
                    continue
                g_diff = _color_arr(gspec["diffuse"])
                g_sampled = _sample_tiled_masked_rgba_np(np, g_diff, out_w, out_h, gspec["uv"], gys, gxs)
                g_lin = _apply_layer_tint_np(np, _srgb_to_linear_np(np, g_sampled[:, :3]), gspec["tint"])
                w3 = w[gys, gxs, None].astype(np.float32)
                albedo_lin[gys, gxs] = albedo_lin[gys, gxs] * (1.0 - w3) + g_lin * w3
                if resp_gb is not None and gspec.get("material") is not None:
                    g_mat = np.ascontiguousarray(_color_arr(gspec["material"])[..., 1:3])
                    g_mat_s = _sample_tiled_masked_rgba_np(np, g_mat, out_w, out_h, gspec["uv"], gys, gxs)
                    resp_gb[gys, gxs] = resp_gb[gys, gxs] * (1.0 - w3) + g_mat_s * w3
                if out_normal_ts is not None and gspec.get("normal") is not None:
                    g_norm = np.ascontiguousarray(_normal_arr(gspec["normal"])[..., :3])
                    g_norm_s = _sample_tiled_masked_rgba_np(np, g_norm, out_w, out_h, gspec["uv"], gys, gxs)
                    gn = _rotate_layer_normal_np(np, _unpack_normal_np(np, g_norm_s), gspec["uv"])
                    neutral = np.array([0.0, 0.0, 1.0], dtype=np.float32)
                    soiled = _safe_normalize_np(np, neutral * (1.0 - w3) + gn * w3)
                    out_normal_ts[gys, gxs] = _layer_rnm_np(np, out_normal_ts[gys, gxs], soiled)

        if dm_rgba is not None and any(spec["scratch_steps"] is not None or spec["scratch_tint"] is not None for spec in detail_specs.values()):
            wear = dm_rgba[..., 0]
            for slot, spec in detail_specs.items():
                slot_wear = np.where(slot_idx == slot, wear, 0.0)
                if not np.any(slot_wear > 1e-5):
                    continue
                if resp_gb is not None and spec["scratch_steps"] is not None:
                    rs, ms = spec["scratch_steps"]
                    resp_gb[..., 0] = resp_gb[..., 0] + (1.0 - resp_gb[..., 0]) * rs * slot_wear
                    resp_gb[..., 1] = resp_gb[..., 1] + ms * slot_wear
                if spec["scratch_tint"] is not None and spec["scratch_tint"][3] > 1e-5:
                    st = spec["scratch_tint"]
                    amount = np.clip(st[3] * slot_wear, 0.0, 1.0)[..., None]
                    st_rgb = np.array(st[:3], dtype=np.float32)
                    scratched = _srgb_to_linear_np(np, _overlay_blend_np(np, slot_wear[..., None], st_rgb))
                    albedo_lin = albedo_lin * (1.0 - amount) + scratched * amount

        if overlay_path is not None:
            over_rgba = _resize_rgba_np(np, _color_arr(overlay_path), out_w, out_h)
            over = np.clip(over_rgba[..., :3], 0.0, 1.0)
            if overlay_luma_bits:
                luma_over = np.broadcast_to(
                    (over[..., 0] * 0.299 + over[..., 1] * 0.587 + over[..., 2] * 0.114)[..., None],
                    over.shape,
                )
                luma_sel = ((overlay_luma_bits & (1 << slot_idx)) != 0)[..., None]
                over = np.where(luma_sel, luma_over, over)
            albedo_lin = _srgb_to_linear_np(np, _overlay_blend_np(np, over, _linear_to_srgb_np(np, albedo_lin)))

        symbol_weight = None
        symbol_inside = None
        if blend_symbol is not None:
            b_diff = _color_arr(blend_symbol["diffuse"])
            b_texel, inside = _sample_clamped_rgba_np(np, b_diff, out_w, out_h, blend_symbol["uv"])
            symbol_inside = inside
            b_col_lin = _apply_layer_tint_np(np, _srgb_to_linear_np(np, b_texel[..., :3]), blend_symbol["tint"])
            amount = np.where(inside, np.clip(b_texel[..., 3] * blend_symbol["opacity"], 0.0, 1.0), 0.0)[..., None]
            albedo_lin = albedo_lin * (1.0 - amount) + b_col_lin * amount

            flags = blend_symbol["flags"]
            sw = (b_texel[..., 3] if (flags & 1) else 1.0) * blend_symbol["opacity"]
            symbol_weight = np.where(inside, sw, 0.0)
            if resp_gb is not None:
                take = symbol_weight * (1.0 if (flags & 4) else 0.0)
                b_mat_gb = np.broadcast_to(np.array([0.66, 0.0], dtype=np.float32), (out_h, out_w, 2)).copy()
                if blend_symbol.get("material") is not None and (flags & 4):
                    bm_texel, _ = _sample_clamped_rgba_np(np, _color_arr(blend_symbol["material"]), out_w, out_h, blend_symbol["uv"])
                    b_mat_gb = bm_texel[..., 1:3]
                resp_gb[..., 0] = (
                    resp_gb[..., 0]
                    + symbol_weight * blend_symbol["surface"][0]
                    + take * (b_mat_gb[..., 0] - resp_gb[..., 0])
                )
                resp_gb[..., 1] = (
                    resp_gb[..., 1]
                    + symbol_weight * blend_symbol["surface"][1]
                    + take * (b_mat_gb[..., 1] - resp_gb[..., 1])
                )

        albedo_lin = albedo_lin * np.array(base_color_rgb, dtype=np.float32)

        if out_normal_ts is not None and blend_symbol is not None and blend_symbol.get("normal") is not None and (blend_symbol["flags"] & 2):
            bn_texel, _ = _sample_clamped_rgba_np(np, _normal_arr(blend_symbol["normal"]), out_w, out_h, blend_symbol["uv"])
            ang = blend_symbol["surface"][2]
            d_norm = _rotate_blend_symbol_normal_np(np, _unpack_normal_np(np, bn_texel), math.cos(ang), math.sin(ang))
            sw3 = symbol_weight[..., None]
            has_sw = (symbol_inside & (symbol_weight > 0.0))[..., None]
            if blend_symbol["flags"] & 8:
                out_normal_ts = np.where(has_sw, d_norm, out_normal_ts)
            else:
                layered_bn = _ver2_layer_normal_np(np, out_normal_ts, d_norm)
                out_normal_ts = np.where(
                    has_sw,
                    _safe_normalize_np(np, out_normal_ts * (1.0 - sw3) + layered_bn * sw3),
                    out_normal_ts,
                )

    elif is_overlay_mode:
        bc = np.array(base_color_rgb, dtype=np.float32)
        albedo_lin = base_lin * bc
        base_mean = float(
            np.mean(base_lin[..., 0] * 0.2126 + base_lin[..., 1] * 0.7152 + base_lin[..., 2] * 0.0722)
        )
        for slot, spec in sorted(detail_specs.items()):
            w = np.clip(raw_mask[..., slot] * spec["opacity"], 0.0, 1.0)[..., None]
            tint_lin = [_srgb_to_linear_scalar(spec["tint"][i]) for i in range(3)] + [spec["tint"][3]]
            if spec["flags"] & 1:
                diff_src = _color_arr(spec["diffuse"])
                sampled = _sample_tiled_rgba_np(np, diff_src, out_w, out_h, spec["uv"])
                col_lin = _srgb_to_linear_np(np, sampled[..., :3])
                mean_l = float(
                    np.mean(col_lin[..., 0] * 0.2126 + col_lin[..., 1] * 0.7152 + col_lin[..., 2] * 0.0722)
                )
                dyed = _layer_dye_linear_np(np, col_lin, tint_lin, mean_l, 1.0) * bc
                albedo_lin = albedo_lin * (1.0 - w) + dyed * w
            else:
                dyed = _layer_dye_linear_np(np, albedo_lin, tint_lin, base_mean, 1.0)
                albedo_lin = albedo_lin * (1.0 - w) + dyed * w
            if out_normal_ts is not None and spec.get("normal") is not None and (spec["flags"] & 2):
                norm_sampled = _sample_tiled_rgba_np(np, _normal_arr(spec["normal"]), out_w, out_h, spec["uv"])
                ln = _rotate_layer_normal_np(np, _unpack_normal_np(np, norm_sampled), spec["uv"])
                neutral = np.array([0.0, 0.0, 1.0], dtype=np.float32)
                detail_n = _safe_normalize_np(np, neutral * (1.0 - w) + ln * w)
                out_normal_ts = _layer_rnm_np(np, out_normal_ts, detail_n)
            if resp_gb is not None and spec.get("material") is not None and (spec["flags"] & 4):
                mat_sampled = _sample_tiled_rgba_np(np, _color_arr(spec["material"]), out_w, out_h, spec["uv"])
                resp_gb = resp_gb * (1.0 - w) + mat_sampled[..., 1:3] * w

    elif needs_hair_bake and hair_dye is not None:
        albedo_lin = _apply_layer_tint_np(np, base_lin, hair_dye)

    save_jobs: list[tuple[Any, Path]] = []
    if needs_base_bake:
        srgb = np.clip(_linear_to_srgb_np(np, albedo_lin) * 255.0, 0.0, 255.0).round().astype(np.uint8)
        if base_canvas_rgba is None:
            save_jobs.append((Image.fromarray(srgb, "RGB"), out_base))
        else:
            alpha_u8 = np.clip(base_canvas_rgba[..., 3] * 255.0, 0.0, 255.0).round().astype(np.uint8)
            if int(alpha_u8.min()) == 255:
                save_jobs.append((Image.fromarray(srgb, "RGB"), out_base))
            else:
                rgba_u8 = np.dstack((srgb, alpha_u8))
                save_jobs.append((Image.fromarray(rgba_u8, "RGBA"), out_base))
        result["base_path"] = str(out_base)

    if needs_orm_bake and resp_gb is not None:
        rough = np.clip(resp_gb[..., 0], 0.045, 1.0)
        metal = np.clip(resp_gb[..., 1], 0.0, 1.0)
        if resp_kind == "skin":
            rough = np.minimum(rough, 0.7)
            metal = np.zeros_like(metal)
        elif resp_kind == "hair":
            metal = np.zeros_like(metal)
        orm_u8 = np.empty((out_h, out_w, 3), dtype=np.uint8)
        orm_u8[..., 0] = np.clip(resp_r * 255.0, 0.0, 255.0).round().astype(np.uint8)
        orm_u8[..., 1] = np.clip(rough * 255.0, 0.0, 255.0).round().astype(np.uint8)
        orm_u8[..., 2] = np.clip(metal * 255.0, 0.0, 255.0).round().astype(np.uint8)
        save_jobs.append((Image.fromarray(orm_u8, "RGB"), out_orm))
        result["metallic_roughness_path"] = str(out_orm)

    if needs_normal_bake and out_normal_ts is not None:
        n_clamped = np.clip(out_normal_ts, -1.0, 1.0) * 0.5 + 0.5
        norm_u8 = np.clip(n_clamped * 255.0, 0.0, 255.0).round().astype(np.uint8)
        save_jobs.append((Image.fromarray(norm_u8, "RGB"), out_normal))
        result["normal_path"] = str(out_normal)

    if len(save_jobs) > 1:
        with ThreadPoolExecutor(max_workers=len(save_jobs)) as pool:
            futures = [pool.submit(_save_png_atomic, img, dest) for img, dest in save_jobs]
            for fut in futures:
                fut.result()
    elif save_jobs:
        _save_png_atomic(save_jobs[0][0], save_jobs[0][1])

    return result


def _canonical_source_key(source: Mapping[str, Any]) -> str:
    """Stable hash key for deduplicating identical `preview_core_material_source` dicts."""
    payload = {
        "package": str(source.get("package") or "").strip(),
        "cull_back_faces": source.get("cull_back_faces"),
        "batch": source.get("batch"),
        "conservation": source.get("conservation"),
    }
    encoded = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _source_package_dir(source: Mapping[str, Any]) -> Path | None:
    pkg_text = str(source.get("package") or "").strip()
    if not pkg_text:
        return None
    pkg_path = Path(pkg_text)
    return pkg_path.parent if (pkg_path.is_file() or pkg_path.suffix.lower() == ".json") else pkg_path


def _source_cache_dir(source: Mapping[str, Any], cache_dir: Path | None) -> Path:
    if cache_dir is not None:
        return cache_dir
    package_dir = _source_package_dir(source)
    if package_dir is not None and package_dir.is_dir():
        return package_dir / "baked_layers"
    return Path(tempfile.gettempdir()) / "cdmw_baked_layers"


def _estimate_layered_source_dims(source: Mapping[str, Any]) -> tuple[int, int] | None:
    """Estimate natural (width, height) of a layered bake using file headers only."""
    if not isinstance(source, Mapping):
        return None
    batch = source.get("batch")
    if not isinstance(batch, Mapping):
        return None
    raw_layers_seq = batch.get("material_layers")
    if not isinstance(raw_layers_seq, Sequence) or isinstance(raw_layers_seq, (str, bytes)) or not raw_layers_seq:
        return None
    package_dir = _source_package_dir(source)
    raw_layers = [layer for layer in raw_layers_seq if isinstance(layer, Mapping)]
    primary_dims: list[tuple[int, int]] = []
    for slot in ("base", "normal", "material", "height"):
        dims = _image_dimensions(_dds_slot_path(batch, slot, package_dir))
        if dims is not None:
            primary_dims.append(dims)
    for layer in raw_layers:
        role = str(layer.get("layer_role") or "").strip().casefold()
        for attr in ("diffuse", "normal", "material", "height", "mask", "detail_mask"):
            if role in {"detail", "grime"} and attr in {"diffuse", "normal", "material", "height"}:
                continue
            dims = _image_dimensions(_layer_resource_path(layer, attr, package_dir))
            if dims is not None:
                primary_dims.append(dims)
    out_w = max((w for w, _h in primary_dims), default=256)
    out_h = max((h for _w, h in primary_dims), default=256)

    conservation = source.get("conservation")
    param_idx, _hair_idx = _parameter_index(conservation if isinstance(conservation, Mapping) else None)
    for layer in raw_layers:
        role = str(layer.get("layer_role") or "").strip().casefold()
        ch = str(layer.get("mask_channel") or "r").strip().casefold()
        if ch not in _CHANNEL_INDEX:
            ch = "r"
        params = param_idx.get(_layer_param_key(layer), ())
        if role == "detail":
            uv = _uv_transform_for_layer(layer, params, ch, is_grime=False)
        elif role == "overlay":
            uv = list(pac_blend_layer_uv_transform(params) if params else IDENTITY_UV_TRANSFORM)
        else:
            continue
        a0, a1, a2, a3 = (float(uv[i]) for i in range(4))
        for attr in ("diffuse", "normal", "material"):
            dims = _image_dimensions(_layer_resource_path(layer, attr, package_dir))
            if dims is None:
                continue
            sw, sh = dims
            out_w = max(out_w, max(1, int(math.ceil(math.hypot(a0 * sw, a1 * sh)))))
            out_h = max(out_h, max(1, int(math.ceil(math.hypot(a2 * sw, a3 * sh)))))
    return (out_w, out_h)


def resolve_glb_layer_bake_max_size(
    submeshes: Sequence[Any],
    *,
    max_size: int = DEFAULT_LAYER_BAKE_MAX_SIZE,
    pixel_budget: int = DEFAULT_GLB_LAYER_BAKE_PIXEL_BUDGET,
) -> int:
    """Choose the largest ladder resolution whose combined baked pixels fit under the GLB budget."""
    cap_top = max(1, int(max_size))
    if pixel_budget <= 0:
        return cap_top
    unique_sources: dict[str, Mapping[str, Any]] = {}
    for submesh in tuple(submeshes or ()):
        if getattr(submesh, "interchange_material", None):
            continue
        overrides = getattr(submesh, "preview_native_material_overrides", None)
        if not isinstance(overrides, Mapping):
            continue
        source = overrides.get("preview_core_material_source")
        if not isinstance(source, Mapping):
            continue
        batch = source.get("batch")
        if not isinstance(batch, Mapping) or not batch.get("material_layers"):
            continue
        key = _canonical_source_key(source)
        unique_sources.setdefault(key, source)
    if len(unique_sources) <= 1:
        return cap_top
    dims_list = [d for src in unique_sources.values() if (d := _estimate_layered_source_dims(src)) is not None]
    if len(dims_list) <= 1:
        return cap_top
    ladder = [cap_top] + [step for step in _GLB_BAKE_RES_LADDER if step < cap_top]
    for cand in ladder:
        total_pixels = sum(min(w, cand) * min(h, cand) for w, h in dims_list)
        if total_pixels <= pixel_budget:
            return cand
    return ladder[-1]


def _collect_source_dds_paths(source: Mapping[str, Any]) -> tuple[list[Path], list[Path]]:
    """Collect candidate color/normal `.dds` input paths for batch DirectXTex pre-decoding."""
    color_paths: list[Path] = []
    normal_paths: list[Path] = []
    batch = source.get("batch")
    if not isinstance(batch, Mapping):
        return color_paths, normal_paths
    package_dir = _source_package_dir(source)
    for slot in ("base", "material", "height"):
        p = _dds_slot_path(batch, slot, package_dir)
        if p is not None and p.suffix.lower() == ".dds":
            color_paths.append(p)
    p_norm = _dds_slot_path(batch, "normal", package_dir)
    if p_norm is not None and p_norm.suffix.lower() == ".dds":
        normal_paths.append(p_norm)
    raw_layers = batch.get("material_layers")
    if isinstance(raw_layers, Sequence) and not isinstance(raw_layers, (str, bytes)):
        for layer in raw_layers:
            if not isinstance(layer, Mapping):
                continue
            for attr in ("diffuse", "material", "height", "mask", "detail_mask"):
                p = _layer_resource_path(layer, attr, package_dir)
                if p is not None and p.suffix.lower() == ".dds":
                    color_paths.append(p)
            pn = _layer_resource_path(layer, "normal", package_dir)
            if pn is not None and pn.suffix.lower() == ".dds":
                normal_paths.append(pn)
    conservation = source.get("conservation")
    if isinstance(conservation, Mapping):
        params = conservation.get("parameters")
        if isinstance(params, Sequence) and not isinstance(params, (str, bytes)):
            for parameter in params:
                if not isinstance(parameter, Mapping):
                    continue
                pname = str(parameter.get("parameter_name", "") or "").casefold()
                for field in ("resolved_source_path", "value"):
                    p = _resolve_pkg_path(parameter.get(field), package_dir)
                    if p is not None and p.suffix.lower() == ".dds":
                        if "normal" in pname:
                            normal_paths.append(p)
                        else:
                            color_paths.append(p)
                        break
    return color_paths, normal_paths


def prebake_preview_core_materials(
    submeshes: Sequence[Any],
    *,
    cache_dir: Path | None = None,
    max_size: int = DEFAULT_LAYER_BAKE_MAX_SIZE,
) -> dict[int, dict[str, Any]]:
    """Batch-decode DDS inputs and bake unique layered materials across submeshes in parallel."""
    submesh_list = list(submeshes or ())
    unique_sources: dict[str, Mapping[str, Any]] = {}
    submesh_keys: dict[int, str] = {}
    for idx, submesh in enumerate(submesh_list):
        if getattr(submesh, "interchange_material", None):
            continue
        overrides = getattr(submesh, "preview_native_material_overrides", None)
        if not isinstance(overrides, Mapping):
            continue
        source = overrides.get("preview_core_material_source")
        if not isinstance(source, Mapping):
            continue
        batch = source.get("batch")
        if not isinstance(batch, Mapping) or not batch.get("material_layers"):
            continue
        key = _canonical_source_key(source)
        unique_sources.setdefault(key, source)
        submesh_keys[idx] = key

    if not unique_sources:
        return {}

    color_by_cache: dict[Path, list[Path]] = {}
    normal_by_cache: dict[Path, list[Path]] = {}
    source_cache_dirs: dict[str, Path] = {}
    for key, source in unique_sources.items():
        dds_cache = _source_cache_dir(source, cache_dir) / "_dds_png"
        source_cache_dirs[key] = dds_cache
        c_paths, n_paths = _collect_source_dds_paths(source)
        if c_paths:
            color_by_cache.setdefault(dds_cache, []).extend(c_paths)
        if n_paths:
            normal_by_cache.setdefault(dds_cache, []).extend(n_paths)

    predecoded_color_by_cache: dict[Path, dict[Path, Path]] = {
        dds_cache: _predecode_dds_batch(paths, dds_cache, is_normal=False)
        for dds_cache, paths in color_by_cache.items()
    }
    predecoded_normal_by_cache: dict[Path, dict[Path, Path]] = {
        dds_cache: _predecode_dds_batch(paths, dds_cache, is_normal=True)
        for dds_cache, paths in normal_by_cache.items()
    }

    decoded_cache: dict[tuple[Path, bool], Any] = {}
    decoded_cache_lock = threading.Lock()

    def _run_one(key: str, source: Mapping[str, Any]) -> dict[str, Any]:
        dds_cache = source_cache_dirs[key]
        pre_c = predecoded_color_by_cache.get(dds_cache)
        pre_n = predecoded_normal_by_cache.get(dds_cache)
        try:
            return bake_preview_core_material(
                source,
                cache_dir=cache_dir,
                max_size=max_size,
                _predecoded_color=pre_c,
                _predecoded_normal=pre_n,
                _decoded_cache=decoded_cache,
                _decoded_cache_lock=decoded_cache_lock,
            )
        except TypeError:
            return bake_preview_core_material(source)

    baked_by_key: dict[str, dict[str, Any]] = {}
    items = list(unique_sources.items())
    if len(items) == 1:
        k, src = items[0]
        baked_by_key[k] = _run_one(k, src)
    else:
        cpu_count = os.cpu_count() or 2
        worker_cap = 1 if int(max_size) > 4096 else 2 if int(max_size) > 2048 else 4
        max_workers = max(1, min(worker_cap, cpu_count, len(items)))
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {key: pool.submit(_run_one, key, src) for key, src in items}
            for key, fut in futures.items():
                baked_by_key[key] = fut.result()

    return {idx: dict(baked_by_key[key]) for idx, key in submesh_keys.items() if key in baked_by_key}


__all__ = [
    "DEFAULT_GLB_LAYER_BAKE_PIXEL_BUDGET",
    "DEFAULT_LAYER_BAKE_MAX_SIZE",
    "bake_preview_core_material",
    "prebake_preview_core_materials",
    "resolve_glb_layer_bake_max_size",
]
