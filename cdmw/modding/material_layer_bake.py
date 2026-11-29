"""CPU-side compositing for Crimson Desert layered Preview Core materials.

Bakes Ver2 `_colorBlendingMaskTexture` detail/grime material graphs into
standard glTF `baseColorTexture` and `metallicRoughnessTexture` PNGs so Blender
displays rich multi-layer materials accurately without needing custom shaders.
Pure Python + NumPy + Pillow (no Qt dependency), usable from both UI and
headless Blender Bridge workers.
"""

from __future__ import annotations

import hashlib
import json
import math
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from cdmw.core.atomic_file import atomic_write_bytes
from cdmw.domain.material_layer_uv import (
    IDENTITY_UV_TRANSFORM,
    pac_color_bytes,
    pac_grime_blend_bytes,
    pac_grime_uv_transform,
    pac_layer_uv_transform,
)

_CHANNEL_INDEX = {"r": 0, "g": 1, "b": 2}
_VER2_FAMILIES = frozenset(
    {
        "skinnedmeshstandard_ver2",
        "skinnedmeshcloth_ver2",
        "skinnedmeshfur_ver2",
        "skinnedmeshemissive_ver2",
        "skinnedmeshamplifiedglare_ver2",
        "skinnedmeshwing_ver2",
        "skinnedmeshposter_ver2",
        "meshstandard_ver2",
    }
)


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


def _layer_resource_path(layer: Mapping[str, Any], role: str, package_dir: Path | None) -> Path | None:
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


def _srgb_to_linear_np(np, arr):
    c = np.clip(arr, 0.0, 1.0)
    return np.where(c <= 0.04045, c / 12.92, np.power((c + 0.055) / 1.055, 2.4))


def _linear_to_srgb_np(np, arr):
    c = np.clip(arr, 0.0, 1.0)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * np.power(np.maximum(c, 1e-12), 1.0 / 2.4) - 0.055)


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
    overlay = np.where(
        grey_srgb < 0.5,
        2.0 * grey_srgb * tint_rgb,
        1.0 - 2.0 * (1.0 - grey_srgb) * (1.0 - tint_rgb),
    )
    tinted_lin = _srgb_to_linear_np(np, overlay)
    return color_lin * (1.0 - alpha) + tinted_lin * alpha


def _predecode_dds_batch(dds_paths: Sequence[Path], png_cache_dir: Path) -> dict[Path, Path]:
    """Batch-decode unique `.dds` inputs once via DirectXTex and cache PNG copies."""

    out: dict[Path, Path] = {}
    missing_paths: list[tuple[Path, str, Path]] = []
    seen: set[Path] = set()
    png_cache_dir.mkdir(parents=True, exist_ok=True)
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
            sig = f"{resolved}|{int(st.st_size)}|{int(st.st_mtime_ns)}"
        except OSError:
            sig = str(resolved)
        digest = hashlib.sha256(sig.encode("utf-8")).hexdigest()[:20]
        cached_png = png_cache_dir / f"{digest}.png"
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
            slot_kind="base",
            srgb="auto",
            normal_space="directx",
            requested_mip=0,
            output_pixel_type="rgba8",
        )
        jobs.append(
            {
                "dds_path": str(resolved),
                "max_dimension": 0,
                "slot_kind": "base",
                "srgb": "auto",
                "normal_space": "directx",
                "requested_mip": 0,
                "output_pixel_type": "rgba8",
            }
        )
        job_map.append((resolved, cached_png, job_key))

    try:
        results = ensure_directxtex_dds_preview_pngs(jobs, include_job_keys=True)
    except Exception:  # noqa: BLE001
        return out

    for resolved, cached_png, job_key in job_map:
        decoded_raw = results.get(job_key)
        if decoded_raw is None:
            continue
        decoded_path = Path(decoded_raw)
        if not decoded_path.is_file():
            continue
        try:
            atomic_write_bytes(cached_png, decoded_path.read_bytes())
            out[resolved] = cached_png
        except OSError:
            out[resolved] = decoded_path
    return out


def _decode_rgba_cached(
    path: Path,
    cache: dict[Path, Any],
    predecoded_pngs: Mapping[Path, Path] | None = None,
):
    key = path.resolve()
    cached = cache.get(key)
    if cached is not None:
        return cached
    import numpy as np
    from PIL import Image

    predecoded = predecoded_pngs.get(key) if predecoded_pngs else None
    if predecoded is not None and predecoded.is_file():
        with Image.open(predecoded) as img:
            arr = np.asarray(img.convert("RGBA"), dtype=np.float32) / 255.0
        cache[key] = arr
        return arr

    from cdmw.modding.mesh_interchange_materials import _decode_non_png_to_rgba

    img = _decode_non_png_to_rgba(key, key.read_bytes(), is_normal=False)
    arr = np.asarray(img.convert("RGBA"), dtype=np.float32) / 255.0
    cache[key] = arr
    return arr


def _sample_tiled_rgba_np(np, src_rgba, out_w: int, out_h: int, uv_transform: Sequence[float]):
    """Bilinearly sample wrapped UVs `u' = a0*u + a2*v + a4, v' = a1*u + a3*v + a5`."""
    sh, sw = src_rgba.shape[:2]
    a0, a1, a2, a3, tx, ty = (float(uv_transform[i]) for i in range(6))
    ux = (np.arange(out_w, dtype=np.float64) + 0.5) / float(out_w)
    vy = (np.arange(out_h, dtype=np.float64) + 0.5) / float(out_h)

    lu = (a0 * ux[None, :] + a2 * vy[:, None] + tx) % 1.0
    lv = (a1 * ux[None, :] + a3 * vy[:, None] + ty) % 1.0

    fx = lu * sw - 0.5
    fy = lv * sh - 0.5
    x0 = np.floor(fx).astype(np.int32)
    y0 = np.floor(fy).astype(np.int32)
    wx = (fx - x0).astype(np.float32)[..., None]
    wy = (fy - y0).astype(np.float32)[..., None]

    x0_w = np.mod(x0, sw)
    y0_w = np.mod(y0, sh)
    x1_w = np.mod(x0 + 1, sw)
    y1_w = np.mod(y0 + 1, sh)

    c00 = src_rgba[y0_w, x0_w]
    c10 = src_rgba[y0_w, x1_w]
    c01 = src_rgba[y1_w, x0_w]
    c11 = src_rgba[y1_w, x1_w]
    return (c00 * (1.0 - wx) + c10 * wx) * (1.0 - wy) + (c01 * (1.0 - wx) + c11 * wx) * wy


def _resize_rgba_np(np, src_rgba, out_w: int, out_h: int):
    sh, sw = src_rgba.shape[:2]
    if sw == out_w and sh == out_h:
        return src_rgba
    from PIL import Image

    pil = Image.fromarray((np.clip(src_rgba, 0.0, 1.0) * 255.0).round().astype(np.uint8), "RGBA")
    resized = pil.resize((out_w, out_h), Image.Resampling.BILINEAR)
    return np.asarray(resized, dtype=np.float32) / 255.0


def _parameter_index(conservation: Mapping[str, Any] | None) -> dict[tuple[str, str, int], list[tuple[str, object]]]:
    params = (conservation or {}).get("parameters") or ()
    if not isinstance(params, Sequence) or isinstance(params, (str, bytes)):
        return {}
    try:
        from cdmw.services.mesh_rust_preview_package import _preview_core_layer_parameter_index

        return _preview_core_layer_parameter_index(params)
    except Exception:  # noqa: BLE001
        return {}


def _detail_mask_from_params(parameters: Sequence[tuple[str, object]], package_dir: Path | None) -> Path | None:
    for name, value in parameters:
        if str(name).casefold().lstrip("_") == "detailmasktexture":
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


def _uv_transform_for_layer(layer: Mapping[str, Any], parameters: Sequence[tuple[str, object]], channel: str, *, is_grime: bool) -> list[float]:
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
    elif parameters:
        return [float(v) for v in pac_layer_uv_transform(parameters, channel)]
    return list(IDENTITY_UV_TRANSFORM)


def _layer_tint_for(layer: Mapping[str, Any], parameters: Sequence[tuple[str, object]], channel: str, *, is_grime: bool) -> list[float]:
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


def _resolve_int(val: object, default: int) -> int:
    try:
        return int(str(val).strip(), 0) if isinstance(val, str) else int(val)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return default


def bake_preview_core_material(
    source: Mapping[str, Any],
    *,
    cache_dir: Path | None = None,
    max_size: int = 1024,
) -> dict[str, Any]:
    """Composite layered Preview Core materials to cached base-color & ORM PNGs."""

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
        package_dir = pkg_path.parent if pkg_path.is_file() else pkg_path

    raw_layers = batch.get("material_layers")
    if not isinstance(raw_layers, Sequence) or isinstance(raw_layers, (str, bytes)):
        return result

    detail_by_slot: dict[int, Mapping[str, Any]] = {}
    grime_by_slot: dict[int, Mapping[str, Any]] = {}
    base_layer: Mapping[str, Any] | None = None
    for layer in raw_layers:
        if not isinstance(layer, Mapping):
            continue
        role = str(layer.get("layer_role") or "").strip().casefold()
        ch = str(layer.get("mask_channel") or "").strip().casefold()
        if role == "base" and base_layer is None:
            base_layer = layer
        elif role == "detail" and ch in _CHANNEL_INDEX and _CHANNEL_INDEX[ch] not in detail_by_slot:
            detail_by_slot[_CHANNEL_INDEX[ch]] = layer
        elif role == "grime" and ch in _CHANNEL_INDEX and _CHANNEL_INDEX[ch] not in grime_by_slot:
            grime_by_slot[_CHANNEL_INDEX[ch]] = layer

    if not detail_by_slot:
        return result

    blend_mask_path: Path | None = None
    for slot in sorted(detail_by_slot):
        blend_mask_path = _layer_resource_path(detail_by_slot[slot], "mask", package_dir)
        if blend_mask_path is not None:
            break
    if blend_mask_path is None:
        return result

    detail_diffuses = {
        slot: _layer_resource_path(layer, "diffuse", package_dir)
        for slot, layer in detail_by_slot.items()
    }
    if not any(path is not None for path in detail_diffuses.values()):
        return result

    conservation = source.get("conservation")
    param_idx = _parameter_index(conservation if isinstance(conservation, Mapping) else None)

    is_ver2 = (
        "ver2" in str(batch.get("shader_family") or "").casefold()
        or any(
            str(l.get("mask_parameter") or "").strip() == "_colorBlendingMaskTexture"
            or str(l.get("shader_family") or "").strip().casefold() in _VER2_FAMILIES
            or "ver2" in str(l.get("shader_family") or "").strip().casefold()
            for l in detail_by_slot.values()
        )
    )

    raw_base_color = batch.get("base_color")
    base_color_rgb = (
        [_clamp01(raw_base_color[i], 1.0) for i in range(3)]
        if isinstance(raw_base_color, (list, tuple)) and len(raw_base_color) >= 3
        else [1.0, 1.0, 1.0]
    )
    base_diffuse_path = _layer_resource_path(base_layer, "diffuse", package_dir) if base_layer is not None else None
    detail_mask_path: Path | None = None

    detail_specs: dict[int, dict[str, Any]] = {}
    grime_specs: dict[int, dict[str, Any]] = {}
    has_material_map = False

    for slot, layer in sorted(detail_by_slot.items()):
        diff_path = detail_diffuses.get(slot)
        if diff_path is None:
            continue
        ch = "rgb"[slot]
        pkey = (
            str(layer.get("component_scope_id") or ""),
            str(layer.get("owner_wrapper_item_id") or ""),
            _resolve_int(layer.get("material_wrapper_index"), -1),
        )
        params = param_idx.get(pkey, ())
        values = {str(n).casefold(): v for n, v in params} if params else {}
        shift = slot
        blend_flags = _resolve_int(layer.get("blend_flags"), -1)
        if blend_flags < 0:
            blend_flags = ((_resolve_int(values.get("_colorblendingflag"), 0xFFFFFFFF) >> (shift * 4)) & 15) if values else 15
        opacity = layer.get("blend_opacity")
        if opacity is None:
            if values and "_dyeingglobalopacity" in values:
                opacity = ((_resolve_int(values.get("_dyeingglobalopacity"), 0xFFFFFFFF) >> (shift * 8)) & 255) / 255.0
            else:
                opacity = 1.0
        mat_path = _layer_resource_path(layer, "material", package_dir)
        if mat_path is not None and (blend_flags & 4):
            has_material_map = True
        detail_specs[slot] = {
            "diffuse": diff_path,
            "material": mat_path,
            "uv": _uv_transform_for_layer(layer, params, ch, is_grime=False),
            "tint": _layer_tint_for(layer, params, ch, is_grime=False),
            "opacity": _clamp01(opacity, 1.0),
            "flags": blend_flags,
        }

    for slot, layer in sorted(grime_by_slot.items()):
        diff_path = _layer_resource_path(layer, "diffuse", package_dir)
        if diff_path is None:
            continue
        ch = "rgb"[slot]
        pkey = (
            str(layer.get("component_scope_id") or ""),
            str(layer.get("owner_wrapper_item_id") or ""),
            _resolve_int(layer.get("material_wrapper_index"), -1),
        )
        params = param_idx.get(pkey, ())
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
            vals_clean = {str(n).casefold().lstrip("_"): v for n, v in params}
            dm = _detail_mask_from_params(list(vals_clean.items()), package_dir)
        if dm is None:
            continue
        detail_mask_path = detail_mask_path or dm
        mat_path = _layer_resource_path(layer, "material", package_dir)
        if mat_path is not None:
            has_material_map = True
        grime_specs[slot] = {
            "diffuse": diff_path,
            "material": mat_path,
            "uv": _uv_transform_for_layer(layer, params, ch, is_grime=True),
            "tint": _layer_tint_for(layer, params, ch, is_grime=True),
            "ramp": [grime_blend[0] / 255.0, grime_blend[1] / 255.0, grime_blend[2] * 2.0 / 255.0],
        }

    if not detail_specs:
        return result

    target_cache = cache_dir
    if target_cache is None:
        if package_dir is not None and package_dir.is_dir():
            target_cache = package_dir / "baked_layers"
        else:
            target_cache = Path(tempfile.gettempdir()) / "cdmw_baked_layers"
    target_cache.mkdir(parents=True, exist_ok=True)

    sig_payload = {
        "v": 1,
        "max_size": int(max_size),
        "is_ver2": is_ver2,
        "base_color": base_color_rgb,
        "mask": _file_sig(blend_mask_path),
        "base_diffuse": _file_sig(base_diffuse_path),
        "detail_mask": _file_sig(detail_mask_path),
        "details": {
            slot: {
                "diffuse": _file_sig(spec["diffuse"]),
                "material": _file_sig(spec["material"]),
                "uv": spec["uv"],
                "tint": spec["tint"],
                "opacity": spec["opacity"],
                "flags": spec["flags"],
            }
            for slot, spec in detail_specs.items()
        },
        "grime": {
            slot: {
                "diffuse": _file_sig(spec["diffuse"]),
                "material": _file_sig(spec["material"]),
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

    if out_base.is_file() and (not has_material_map or out_orm.is_file()):
        result["base_path"] = str(out_base)
        if has_material_map and out_orm.is_file():
            result["metallic_roughness_path"] = str(out_orm)
        return result

    import io
    import numpy as np
    from PIL import Image

    needed_dds: list[Path] = [blend_mask_path]
    if base_diffuse_path is not None:
        needed_dds.append(base_diffuse_path)
    if detail_mask_path is not None:
        needed_dds.append(detail_mask_path)
    for spec in detail_specs.values():
        needed_dds.append(spec["diffuse"])
        if spec["material"] is not None:
            needed_dds.append(spec["material"])
    for gspec in grime_specs.values():
        needed_dds.append(gspec["diffuse"])
        if gspec["material"] is not None:
            needed_dds.append(gspec["material"])
    predecoded_pngs = _predecode_dds_batch(needed_dds, target_cache / "_dds_png")

    decoded_cache: dict[Path, Any] = {}
    mask_rgba = _decode_rgba_cached(blend_mask_path, decoded_cache, predecoded_pngs)
    mh, mw = mask_rgba.shape[:2]
    scale = min(1.0, float(max_size) / float(max(mw, mh, 1))) if max_size > 0 else 1.0
    out_w = max(1, int(round(mw * scale)))
    out_h = max(1, int(round(mh * scale)))
    mask_resized = _resize_rgba_np(np, mask_rgba, out_w, out_h)
    raw_mask = mask_resized[..., :3]

    base_canvas_rgba = (
        _resize_rgba_np(np, _decode_rgba_cached(base_diffuse_path, decoded_cache, predecoded_pngs), out_w, out_h)
        if base_diffuse_path is not None
        else None
    )
    base_lin = (
        _srgb_to_linear_np(np, base_canvas_rgba[..., :3])
        if base_canvas_rgba is not None
        else np.ones((out_h, out_w, 3), dtype=np.float32)
    )

    layer_colors: list[Any] = [base_lin, base_lin, base_lin]
    layer_responses: list[Any] = [
        np.broadcast_to(np.array([0.66, 0.0], dtype=np.float32), (out_h, out_w, 2)).copy()
        for _ in range(3)
    ]
    response_opacities = [0.0, 0.0, 0.0]

    for slot, spec in detail_specs.items():
        diff_src = _decode_rgba_cached(spec["diffuse"], decoded_cache, predecoded_pngs)
        sampled = _sample_tiled_rgba_np(np, diff_src, out_w, out_h, spec["uv"])
        col_lin = _srgb_to_linear_np(np, sampled[..., :3])
        layer_colors[slot] = _apply_layer_tint_np(np, col_lin, spec["tint"])
        if spec["material"] is not None and (spec["flags"] & 4):
            mat_src = _decode_rgba_cached(spec["material"], decoded_cache, predecoded_pngs)
            mat_sampled = _sample_tiled_rgba_np(np, mat_src, out_w, out_h, spec["uv"])
            layer_responses[slot] = mat_sampled[..., 1:3]
            response_opacities[slot] = spec["opacity"]

    resp = None
    if is_ver2:
        r = raw_mask[..., 0]
        g = raw_mask[..., 1]
        b = raw_mask[..., 2]
        mask_sum = r + g + b
        inv_sum = np.where(mask_sum >= 1e-5, 1.0 / np.maximum(mask_sum, 1e-5), 0.0)
        mr = np.where(mask_sum >= 1e-5, r * inv_sum, 1.0)
        mg = np.where(mask_sum >= 1e-5, g * inv_sum, 0.0)
        mb = np.where(mask_sum >= 1e-5, b * inv_sum, 0.0)
        norm_mask = (mr, mg, mb)

        slot_idx = np.where((mr >= mg) & (mr >= mb), 0, np.where(mg >= mb, 1, 2))
        albedo_lin = np.where(
            slot_idx[..., None] == 0,
            layer_colors[0],
            np.where(slot_idx[..., None] == 1, layer_colors[1], layer_colors[2]),
        )

        if has_material_map:
            resp = layer_responses[0] * response_opacities[0]
            w_g = np.clip(b * 0.0 + np.clip(g, 0.0, 1.0) * response_opacities[1], 0.0, 1.0)[..., None]
            resp = resp * (1.0 - w_g) + layer_responses[1] * w_g
            w_b = np.clip(np.clip(b, 0.0, 1.0) * response_opacities[2], 0.0, 1.0)[..., None]
            resp = resp * (1.0 - w_b) + layer_responses[2] * w_b

        if detail_mask_path is not None and grime_specs:
            dm_rgba = _resize_rgba_np(np, _decode_rgba_cached(detail_mask_path, decoded_cache, predecoded_pngs), out_w, out_h)
            dg = dm_rgba[..., 1]
            for slot, gspec in grime_specs.items():
                low, high, intensity = gspec["ramp"]
                high = min(max(high, low + 0.005), 1.0)
                t = np.clip((dg - low) / (high - low), 0.0, 1.0)
                w = np.clip(t * t * (3.0 - 2.0 * t) * intensity, 0.0, 1.0)
                w = w * (norm_mask[slot] > 1e-5) * (slot_idx == slot)
                if not np.any(w > 1e-4):
                    continue
                g_diff = _decode_rgba_cached(gspec["diffuse"], decoded_cache, predecoded_pngs)
                g_sampled = _sample_tiled_rgba_np(np, g_diff, out_w, out_h, gspec["uv"])
                g_lin = _apply_layer_tint_np(np, _srgb_to_linear_np(np, g_sampled[..., :3]), gspec["tint"])
                w3 = w[..., None]
                albedo_lin = albedo_lin * (1.0 - w3) + g_lin * w3
                if resp is not None and gspec["material"] is not None:
                    g_mat = _decode_rgba_cached(gspec["material"], decoded_cache, predecoded_pngs)
                    g_mat_s = _sample_tiled_rgba_np(np, g_mat, out_w, out_h, gspec["uv"])
                    resp = resp * (1.0 - w3) + g_mat_s[..., 1:3] * w3

        bc = np.array(base_color_rgb, dtype=np.float32)
        albedo_lin = albedo_lin * bc
    else:
        albedo_lin = base_lin.copy()
        for slot in sorted(detail_specs):
            w = np.clip(raw_mask[..., slot] * detail_specs[slot]["opacity"], 0.0, 1.0)[..., None]
            albedo_lin = albedo_lin * (1.0 - w) + layer_colors[slot] * w
        if has_material_map:
            resp = layer_responses[0].copy()
            for slot in (1, 2):
                if slot in detail_specs and response_opacities[slot] > 0.0:
                    w = np.clip(raw_mask[..., slot] * response_opacities[slot], 0.0, 1.0)[..., None]
                    resp = resp * (1.0 - w) + layer_responses[slot] * w
        albedo_lin = albedo_lin * np.array(base_color_rgb, dtype=np.float32)

    srgb = np.clip(_linear_to_srgb_np(np, albedo_lin) * 255.0, 0.0, 255.0).round().astype(np.uint8)
    alpha_u8 = (
        np.clip(base_canvas_rgba[..., 3] * 255.0, 0.0, 255.0).round().astype(np.uint8)
        if base_canvas_rgba is not None
        else np.full((out_h, out_w), 255, dtype=np.uint8)
    )
    rgba_u8 = np.dstack((srgb, alpha_u8))
    buf = io.BytesIO()
    Image.fromarray(rgba_u8, "RGBA").save(buf, format="PNG", compress_level=2)
    atomic_write_bytes(out_base, buf.getvalue())
    result["base_path"] = str(out_base)

    if resp is not None:
        orm_u8 = np.empty((out_h, out_w, 4), dtype=np.uint8)
        orm_u8[..., 0] = 255
        orm_u8[..., 1] = np.clip(np.clip(resp[..., 0], 0.045, 1.0) * 255.0, 0.0, 255.0).round().astype(np.uint8)
        orm_u8[..., 2] = np.clip(np.clip(resp[..., 1], 0.0, 1.0) * 255.0, 0.0, 255.0).round().astype(np.uint8)
        orm_u8[..., 3] = 255
        orm_buf = io.BytesIO()
        Image.fromarray(orm_u8, "RGBA").save(orm_buf, format="PNG", compress_level=2)
        atomic_write_bytes(out_orm, orm_buf.getvalue())
        result["metallic_roughness_path"] = str(out_orm)

    return result


__all__ = ["bake_preview_core_material"]
