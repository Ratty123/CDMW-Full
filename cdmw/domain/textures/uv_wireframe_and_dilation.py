"""Pure NumPy UV island coverage, wireframe overlay, and seam dilation helpers (Stage 1)."""

from __future__ import annotations

from typing import Tuple

import numpy as np


def _prepare_mesh_uvs(
    uvs: np.ndarray,
    indices: np.ndarray,
) -> Tuple[np.ndarray, np.ndarray]:
    uv_arr = np.asarray(uvs, dtype=np.float32)
    idx_arr = np.asarray(indices, dtype=np.int64).reshape(-1)
    if uv_arr.ndim != 2 or uv_arr.shape[1] != 2:
        raise ValueError(f"uvs must have shape (N, 2), got {uv_arr.shape}")
    if idx_arr.size % 3 != 0:
        raise ValueError(f"indices length must be a multiple of 3, got {idx_arr.size}")
    return uv_arr, idx_arr.reshape(-1, 3)


def _uv_to_pixel(u: float, v: float, width: int, height: int, *, v_flip: bool) -> Tuple[float, float]:
    px = float(u) * float(width) - 0.5
    vv = (1.0 - float(v)) if v_flip else float(v)
    py = vv * float(height) - 0.5
    return px, py


def _edge_fn(ax: float, ay: float, bx: float, by: float, px: float, py: float) -> float:
    return (px - ax) * (by - ay) - (py - ay) * (bx - ax)


def rasterize_uv_coverage_mask(
    width: int,
    height: int,
    uvs: np.ndarray,
    indices: np.ndarray,
    *,
    v_flip: bool = False,
) -> np.ndarray:
    """Rasterize triangle UVs into a boolean (height, width) texel coverage mask."""
    w, h = int(width), int(height)
    if w <= 0 or h <= 0:
        raise ValueError(f"Invalid mask dimensions {w}x{h}")
    uv_arr, tris = _prepare_mesh_uvs(uvs, indices)
    mask = np.zeros((h, w), dtype=bool)
    n_verts = uv_arr.shape[0]

    for tri in tris:
        i0, i1, i2 = int(tri[0]), int(tri[1]), int(tri[2])
        if min(i0, i1, i2) < 0 or max(i0, i1, i2) >= n_verts:
            continue
        p0 = _uv_to_pixel(uv_arr[i0, 0], uv_arr[i0, 1], w, h, v_flip=v_flip)
        p1 = _uv_to_pixel(uv_arr[i1, 0], uv_arr[i1, 1], w, h, v_flip=v_flip)
        p2 = _uv_to_pixel(uv_arr[i2, 0], uv_arr[i2, 1], w, h, v_flip=v_flip)
        if not all(np.isfinite(val) for pt in (p0, p1, p2) for val in pt):
            continue
        area = _edge_fn(p0[0], p0[1], p1[0], p1[1], p2[0], p2[1])
        if abs(area) <= 1e-6:
            continue
        if area < 0.0:
            p1, p2 = p2, p1
            area = -area
        min_x = max(0, int(np.floor(min(p0[0], p1[0], p2[0]))))
        max_x = min(w - 1, int(np.ceil(max(p0[0], p1[0], p2[0]))))
        min_y = max(0, int(np.floor(min(p0[1], p1[1], p2[1]))))
        max_y = min(h - 1, int(np.ceil(max(p0[1], p1[1], p2[1]))))
        if min_x > max_x or min_y > max_y:
            continue
        xs = np.arange(min_x, max_x + 1, dtype=np.float32)[None, :]
        ys = np.arange(min_y, max_y + 1, dtype=np.float32)[:, None]
        w0 = (xs - p1[0]) * (p2[1] - p1[1]) - (ys - p1[1]) * (p2[0] - p1[0])
        w1 = (xs - p2[0]) * (p0[1] - p2[1]) - (ys - p2[1]) * (p0[0] - p2[0])
        w2 = (xs - p0[0]) * (p1[1] - p0[1]) - (ys - p0[1]) * (p1[0] - p0[0])
        inside = (w0 >= -1e-4) & (w1 >= -1e-4) & (w2 >= -1e-4)
        mask[min_y : max_y + 1, min_x : max_x + 1] |= inside
    return mask


def _draw_line(
    overlay: np.ndarray,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    rgba: Tuple[int, int, int, int],
) -> None:
    h, w = overlay.shape[:2]
    dx = abs(x1 - x0)
    dy = -abs(y1 - y0)
    sx = 1 if x0 < x1 else -1
    sy = 1 if y0 < y1 else -1
    err = dx + dy
    cx, cy = x0, y0
    while True:
        if 0 <= cx < w and 0 <= cy < h:
            overlay[cy, cx] = rgba
        if cx == x1 and cy == y1:
            break
        e2 = 2 * err
        if e2 >= dy:
            err += dy
            cx += sx
        if e2 <= dx:
            err += dx
            cy += sy


def rasterize_uv_wireframe(
    width: int,
    height: int,
    uvs: np.ndarray,
    indices: np.ndarray,
    *,
    color: Tuple[int, int, int, int] = (255, 255, 255, 192),
    v_flip: bool = False,
) -> np.ndarray:
    """Draw a deterministic UV triangle wireframe overlay into a (height, width, 4) uint8 array."""
    w, h = int(width), int(height)
    if w <= 0 or h <= 0:
        raise ValueError(f"Invalid wireframe dimensions {w}x{h}")
    uv_arr, tris = _prepare_mesh_uvs(uvs, indices)
    overlay = np.zeros((h, w, 4), dtype=np.uint8)
    rgba = tuple(max(0, min(255, int(c))) for c in color)
    n_verts = uv_arr.shape[0]

    for tri in tris:
        i0, i1, i2 = int(tri[0]), int(tri[1]), int(tri[2])
        if min(i0, i1, i2) < 0 or max(i0, i1, i2) >= n_verts:
            continue
        pts = [
            _uv_to_pixel(uv_arr[idx, 0], uv_arr[idx, 1], w, h, v_flip=v_flip)
            for idx in (i0, i1, i2)
        ]
        if not all(np.isfinite(val) for pt in pts for val in pt):
            continue
        if max(abs(val) for pt in pts for val in pt) > max(w, h) * 8:
            continue
        ip = [(int(round(px)), int(round(py))) for px, py in pts]
        _draw_line(overlay, ip[0][0], ip[0][1], ip[1][0], ip[1][1], rgba)
        _draw_line(overlay, ip[1][0], ip[1][1], ip[2][0], ip[2][1], rgba)
        _draw_line(overlay, ip[2][0], ip[2][1], ip[0][0], ip[0][1], rgba)
    return overlay


def dilate_uv_seams(
    image: np.ndarray,
    coverage_mask: np.ndarray,
    *,
    radius: int = 8,
    preserve_alpha: bool = False,
) -> np.ndarray:
    """Bleed covered UV-island pixels outward into gutter pixels up to ``radius`` steps.

    Covered texels remain byte-exact. When ``preserve_alpha`` is True on an RGBA
    image, only RGB channels bleed into gutter texels while original alpha stays intact.
    """
    src = np.asarray(image, dtype=np.uint8)
    mask = np.asarray(coverage_mask, dtype=bool)
    if src.ndim not in (2, 3) or mask.shape != src.shape[:2]:
        raise ValueError(f"Mismatched image shape {src.shape} and mask shape {mask.shape}")
    out = src.copy()
    steps = max(0, int(radius))
    if steps == 0 or not np.any(mask):
        return out

    known = mask.copy()
    h, w = mask.shape
    channels = 1 if out.ndim == 2 else out.shape[2]
    work = out[..., None].astype(np.float32) if out.ndim == 2 else out.astype(np.float32)
    orig_alpha = out[..., 3].copy() if (preserve_alpha and out.ndim == 3 and channels == 4) else None

    offsets = (
        (-1, -1), (0, -1), (1, -1),
        (-1, 0),           (1, 0),
        (-1, 1),  (0, 1),  (1, 1),
    )
    for _ in range(steps):
        if bool(np.all(known)):
            break
        accum = np.zeros((h, w, channels), dtype=np.float32)
        counts = np.zeros((h, w), dtype=np.int32)
        for dx, dy in offsets:
            src_x0 = max(0, -dx)
            src_x1 = min(w, w - dx)
            src_y0 = max(0, -dy)
            src_y1 = min(h, h - dy)
            dst_x0 = max(0, dx)
            dst_x1 = min(w, w + dx)
            dst_y0 = max(0, dy)
            dst_y1 = min(h, h + dy)
            valid = known[src_y0:src_y1, src_x0:src_x1]
            counts[dst_y0:dst_y1, dst_x0:dst_x1] += valid.astype(np.int32)
            accum[dst_y0:dst_y1, dst_x0:dst_x1] += work[src_y0:src_y1, src_x0:src_x1] * valid[..., None]
        frontier = (~known) & (counts > 0)
        if not np.any(frontier):
            break
        work[frontier] = accum[frontier] / counts[frontier, None].astype(np.float32)
        known |= frontier

    rounded = np.clip(np.round(work), 0.0, 255.0).astype(np.uint8)
    result = rounded[..., 0] if out.ndim == 2 else rounded
    if orig_alpha is not None:
        result[..., 3] = orig_alpha
    # Guarantee covered pixels stay strictly byte-exact.
    result[mask] = src[mask]
    return result
