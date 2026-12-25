"""Pure NumPy UV island coverage, wireframe overlay, and seam dilation helpers (Stage 1)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Mapping, Optional, Sequence, Tuple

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
        a, b, c = uv_arr[i0], uv_arr[i1], uv_arr[i2]
        tile = np.floor((a + b + c) / 3.0)
        p0 = _uv_to_pixel(a[0] - tile[0], a[1] - tile[1], w, h, v_flip=v_flip)
        p1 = _uv_to_pixel(b[0] - tile[0], b[1] - tile[1], w, h, v_flip=v_flip)
        p2 = _uv_to_pixel(c[0] - tile[0], c[1] - tile[1], w, h, v_flip=v_flip)
        if not all(np.isfinite(val) for pt in (p0, p1, p2) for val in pt):
            continue
        area = _edge_fn(p0[0], p0[1], p1[0], p1[1], p2[0], p2[1])
        if abs(area) <= 1e-6:
            continue
        if area < 0.0:
            p1, p2 = p2, p1
            area = -area
        min_x = max(-w, int(np.floor(min(p0[0], p1[0], p2[0]))))
        max_x = min(2 * w - 1, int(np.ceil(max(p0[0], p1[0], p2[0]))))
        min_y = max(-h, int(np.floor(min(p0[1], p1[1], p2[1]))))
        max_y = min(2 * h - 1, int(np.ceil(max(p0[1], p1[1], p2[1]))))
        if min_x > max_x or min_y > max_y:
            continue
        xs = np.arange(min_x, max_x + 1, dtype=np.float32)[None, :]
        ys = np.arange(min_y, max_y + 1, dtype=np.float32)[:, None]
        w0 = (xs - p1[0]) * (p2[1] - p1[1]) - (ys - p1[1]) * (p2[0] - p1[0])
        w1 = (xs - p2[0]) * (p0[1] - p2[1]) - (ys - p2[1]) * (p0[0] - p2[0])
        w2 = (xs - p0[0]) * (p1[1] - p0[1]) - (ys - p0[1]) * (p1[0] - p0[0])
        inside = (w0 >= -1e-4) & (w1 >= -1e-4) & (w2 >= -1e-4)
        rows, cols = np.nonzero(inside)
        if rows.size:
            mask[(rows + min_y) % h, (cols + min_x) % w] = True
    return mask


def _draw_lines(overlay: np.ndarray, lines: np.ndarray, rgba: Tuple[int, int, int, int]) -> None:
    """Draw (N, 4) integer x0, y0, x1, y1 lines at once, wrapping around the texture."""
    h, w = overlay.shape[:2]
    lines = np.unique(lines, axis=0)
    steps = np.maximum(np.abs(lines[:, 2] - lines[:, 0]), np.abs(lines[:, 3] - lines[:, 1]))
    ends = np.cumsum(steps + 1)
    first = 0
    while first < len(lines):
        # A few million texels at a time, so that a dense mesh does not need gigabytes.
        done = ends[first - 1] if first else 0
        last = max(first + 1, int(np.searchsorted(ends, done + 4_000_000, side="right")))
        part, counts = lines[first:last], steps[first:last] + 1
        index = np.arange(int(counts.sum())) - np.repeat(np.cumsum(counts) - counts, counts)
        along = index / np.repeat(np.maximum(1, counts - 1), counts)
        x = np.repeat(part[:, 0], counts) + np.repeat(part[:, 2] - part[:, 0], counts) * along
        y = np.repeat(part[:, 1], counts) + np.repeat(part[:, 3] - part[:, 1], counts) * along
        overlay[np.floor(y + 0.5).astype(np.int64) % h, np.floor(x + 0.5).astype(np.int64) % w] = rgba
        first = last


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
    tris = tris[np.all((tris >= 0) & (tris < uv_arr.shape[0]), axis=1)]
    corners = uv_arr[tris]
    corners = corners - np.floor(corners.sum(axis=1, keepdims=True) / 3.0)
    if v_flip:
        corners[..., 1] = 1.0 - corners[..., 1]
    points = corners * np.array([w, h], dtype=np.float32) - 0.5
    usable = np.all(np.isfinite(points) & (np.abs(points) <= max(w, h) * 8), axis=(1, 2))
    points = np.rint(points[usable]).astype(np.int64)
    if len(points):
        lines = np.concatenate([np.concatenate([points[:, i], points[:, j]], axis=1) for i, j in ((0, 1), (1, 2), (2, 0))])
        # An edge shared by two triangles is stored in either direction: draw it once.
        backwards = (lines[:, 0] > lines[:, 2]) | ((lines[:, 0] == lines[:, 2]) & (lines[:, 1] > lines[:, 3]))
        lines[backwards] = lines[backwards][:, [2, 3, 0, 1]]
        _draw_lines(overlay, lines, rgba)
    return overlay


def _renormalize_rgb_normals(rgba_or_rgb: np.ndarray) -> np.ndarray:
    out = rgba_or_rgb.copy()
    vec = out[..., :3].astype(np.float32) / np.float32(127.5) - np.float32(1.0)
    vec[..., 2] = np.maximum(vec[..., 2], np.float32(0.0))
    length = np.linalg.norm(vec, axis=-1, keepdims=True)
    safe = np.where(length > np.float32(1e-5), vec / np.where(length > np.float32(1e-5), length, np.float32(1.0)), np.array([0.0, 0.0, 1.0], dtype=np.float32))
    out[..., :3] = np.clip(np.round((safe * np.float32(0.5) + np.float32(0.5)) * np.float32(255.0)), 0, 255).astype(np.uint8)
    return out


def dilate_uv_seams(
    image: np.ndarray,
    coverage_mask: np.ndarray,
    *,
    radius: int = 8,
    preserve_alpha: bool = False,
    renormalize_normal: bool = False,
) -> np.ndarray:
    """Bleed covered UV-island pixels outward into gutter pixels up to ``radius`` steps.

    Covered texels remain byte-exact. When ``preserve_alpha`` is True on an RGBA
    image, only RGB channels bleed into gutter texels while original alpha stays intact.
    When ``renormalize_normal`` is True, dilated gutter RGB texels are re-normalized
    to unit-length tangent normals before clamping back into ``[0, 255]``.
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
    if renormalize_normal and result.ndim == 3 and result.shape[2] >= 3:
        renormed = _renormalize_rgb_normals(result)
        result[~mask] = renormed[~mask]
    if orig_alpha is not None:
        result[..., 3] = orig_alpha
    # Guarantee covered pixels stay strictly byte-exact.
    result[mask] = src[mask]
    return result


# --- Exact UV overlap (mirror of cdmw_bake::uv_gbuffer) --------------------------------

#: Sub-texel precision of the overlap fill rule: vertices snap to 1/256 texel.
UV_OVERLAP_SUBTEXEL_BITS = 8
UV_WINDING_FRONT = 1
UV_WINDING_MIRRORED = 2
UV_OVERLAP_EMPTY_RGBA = (24, 26, 30, 255)
UV_OVERLAP_SINGLE_RGBA = (104, 108, 116, 255)
UV_OVERLAP_STACKED_RGBA = (255, 86, 48, 255)
UV_OVERLAP_MIRRORED_RGBA = (236, 72, 236, 255)
_NO_MATERIAL = -1


@dataclass(frozen=True)
class UvMaterialOverlap:
    claimed_texels: int = 0
    overlap_texels: int = 0

    @property
    def overlap_fraction(self) -> float:
        return self.overlap_texels / self.claimed_texels if self.claimed_texels else 0.0


@dataclass(frozen=True)
class UvOverlapResult:
    """Where a UV layout lays triangles over each other, texel by texel.

    ``counts`` holds how many triangles claim each texel centre under an exact top-left
    fill rule (triangles that only share an edge or vertex never both claim one), and
    ``windings`` the ``UV_WINDING_*`` bits of those claims. The numbers match
    ``UvGBuffer::build`` in ``cdmw_bake`` for the same layout.
    """

    counts: np.ndarray
    windings: np.ndarray
    claimed_texels: int = 0
    overlap_texels: int = 0
    mirrored_texels: int = 0
    max_claims: int = 0
    per_material: Mapping[int, UvMaterialOverlap] = field(default_factory=dict)

    @property
    def overlap_fraction(self) -> float:
        return self.overlap_texels / self.claimed_texels if self.claimed_texels else 0.0

    @property
    def has_overlap(self) -> bool:
        return self.overlap_texels > 0

    @property
    def overlap_mask(self) -> np.ndarray:
        return self.counts >= 2

    @property
    def mirrored_mask(self) -> np.ndarray:
        return (self.counts >= 2) & (self.windings == (UV_WINDING_FRONT | UV_WINDING_MIRRORED))


def _round_half_away(value: np.float32) -> int:
    x = float(value)
    return int(np.floor(x + 0.5)) if x >= 0.0 else -int(np.floor(-x + 0.5))


def _edge_f32(a, b, p) -> np.float32:
    return (p[0] - a[0]) * (b[1] - a[1]) - (p[1] - a[1]) * (b[0] - a[0])


def compute_uv_overlap(
    width: int,
    height: int,
    uvs: np.ndarray,
    indices: np.ndarray,
    *,
    materials: Optional[Sequence[int]] = None,
    v_flip: bool = False,
) -> UvOverlapResult:
    """Count the triangles claiming each texel, as ``UvGBuffer::build`` does.

    Each triangle is moved into the UV tile holding its centroid and wraps around the
    texture like the Rust raster, so a quad across the ``u = 1`` seam is not an overlap.
    ``materials`` gives each triangle's material (submesh) for the per-material totals,
    which follow the first two distinct materials claiming a texel. This is pure NumPy
    and can take a while on a dense mesh: run it off the UI thread.
    """
    w, h = int(width), int(height)
    if w <= 0 or h <= 0:
        raise ValueError(f"Invalid overlap dimensions {w}x{h}")
    uv_arr, tris = _prepare_mesh_uvs(uvs, indices)
    uv_arr = uv_arr.astype(np.float32, copy=False)
    if materials is None:
        mats = np.zeros(len(tris), dtype=np.int64)
    else:
        mats = np.asarray(materials, dtype=np.int64).reshape(-1)
    if mats.shape != (len(tris),):
        raise ValueError(f"materials must have one entry per triangle ({len(tris)}), got {mats.shape}")
    counts = np.zeros(h * w, dtype=np.int32)
    windings = np.zeros(h * w, dtype=np.uint8)
    first = np.full(h * w, _NO_MATERIAL, dtype=np.int64)
    second = np.full(h * w, _NO_MATERIAL, dtype=np.int64)
    n_verts = uv_arr.shape[0]
    f32 = np.float32
    fw, fh, half, three = f32(w), f32(h), f32(0.5), f32(3.0)
    scale = f32(1 << UV_OVERLAP_SUBTEXEL_BITS)
    shift = UV_OVERLAP_SUBTEXEL_BITS

    for tri_index, tri in enumerate(tris):
        i0, i1, i2 = int(tri[0]), int(tri[1]), int(tri[2])
        if min(i0, i1, i2) < 0 or max(i0, i1, i2) >= n_verts:
            continue
        a, b, c = uv_arr[i0], uv_arr[i1], uv_arr[i2]
        centroid = ((a + b) + c) / three
        tile = np.floor(centroid).astype(np.float32)
        pts = []
        for uv in (a, b, c):
            shifted = uv - tile
            v = (f32(1.0) - shifted[1]) if v_flip else shifted[1]
            pts.append((shifted[0] * fw - half, v * fh - half))
        if not all(np.isfinite(val) for pt in pts for val in pt):
            continue
        p0, p1, p2 = pts
        if abs(float(_edge_f32(p0, p1, p2))) <= 1e-6:
            continue
        q0, q1, q2 = [(_round_half_away(pt[0] * scale), _round_half_away(pt[1] * scale)) for pt in pts]
        area = (q2[0] - q0[0]) * (q1[1] - q0[1]) - (q2[1] - q0[1]) * (q1[0] - q0[0])
        if area == 0:
            continue
        winding = UV_WINDING_FRONT
        if area < 0:
            q1, q2 = q2, q1
            winding = UV_WINDING_MIRRORED
        min_x = max(int(np.floor(min(p0[0], p1[0], p2[0]))), -w)
        max_x = min(int(np.ceil(max(p0[0], p1[0], p2[0]))), w * 2 - 1)
        min_y = max(int(np.floor(min(p0[1], p1[1], p2[1]))), -h)
        max_y = min(int(np.ceil(max(p0[1], p1[1], p2[1]))), h * 2 - 1)
        if min_x > max_x or min_y > max_y:
            continue
        xs = (np.arange(min_x, max_x + 1, dtype=np.int64) << shift)[None, :]
        ys = (np.arange(min_y, max_y + 1, dtype=np.int64) << shift)[:, None]
        inside = np.ones((ys.shape[0], xs.shape[1]), dtype=bool)
        for ea, eb in ((q1, q2), (q2, q0), (q0, q1)):
            e = (xs - ea[0]) * (eb[1] - ea[1]) - (ys - ea[1]) * (eb[0] - ea[0])
            dx, dy = eb[0] - ea[0], eb[1] - ea[1]
            owns_boundary = dy < 0 or (dy == 0 and dx > 0)
            inside &= (e >= 0) if owns_boundary else (e > 0)
        if not inside.any():
            continue
        rows, cols = np.nonzero(inside)
        flat = ((rows + min_y) % h) * w + ((cols + min_x) % w)
        np.add.at(counts, flat, 1)
        np.bitwise_or.at(windings, flat, np.uint8(winding))
        material = int(mats[tri_index])
        unique = np.unique(flat)
        empty = first[unique] == _NO_MATERIAL
        first[unique[empty]] = material
        rest = unique[~empty]
        take_second = (first[rest] != material) & (second[rest] == _NO_MATERIAL)
        second[rest[take_second]] = material

    counts = np.minimum(counts, 255)
    claimed = counts > 0
    overlapped = counts >= 2
    mirrored = overlapped & (windings == (UV_WINDING_FRONT | UV_WINDING_MIRRORED))
    per_material: Dict[int, UvMaterialOverlap] = {}
    for column in (first, second):
        for material in np.unique(column[claimed]):
            if int(material) == _NO_MATERIAL:
                continue
            here = claimed & (column == material)
            prev = per_material.get(int(material), UvMaterialOverlap())
            per_material[int(material)] = UvMaterialOverlap(
                claimed_texels=prev.claimed_texels + int(here.sum()),
                overlap_texels=prev.overlap_texels + int((here & overlapped).sum()),
            )
    return UvOverlapResult(
        counts=counts.astype(np.uint8).reshape(h, w),
        windings=windings.reshape(h, w),
        claimed_texels=int(claimed.sum()),
        overlap_texels=int(overlapped.sum()),
        mirrored_texels=int(mirrored.sum()),
        max_claims=int(counts.max()) if counts.size else 0,
        per_material=dict(sorted(per_material.items())),
    )


def uv_overlap_highlight_rgba8(result: UvOverlapResult, coverage_mask: Optional[np.ndarray] = None) -> np.ndarray:
    """An RGBA8 picture of ``result``, coloured as ``UvGBuffer::overlap_highlight_rgba8``."""
    counts = np.asarray(result.counts)
    out = np.empty(counts.shape + (4,), dtype=np.uint8)
    out[...] = UV_OVERLAP_EMPTY_RGBA
    single = counts == 1
    if coverage_mask is not None:
        single |= np.asarray(coverage_mask, dtype=bool) & (counts == 0)
    out[single] = UV_OVERLAP_SINGLE_RGBA
    out[result.overlap_mask & ~result.mirrored_mask] = UV_OVERLAP_STACKED_RGBA
    out[result.mirrored_mask] = UV_OVERLAP_MIRRORED_RGBA
    return out


def blend_uv_overlap_tint(rgba: np.ndarray, result: UvOverlapResult, *, strength: float = 0.6) -> np.ndarray:
    """Tint the overlapping texels of an (H, W, 4) image so they stand out over any channel."""
    out = np.array(rgba, dtype=np.uint8, copy=True)
    if out.shape[:2] != result.counts.shape:
        return out
    a = float(max(0.0, min(1.0, strength)))
    for mask, colour in (
        (result.overlap_mask & ~result.mirrored_mask, UV_OVERLAP_STACKED_RGBA),
        (result.mirrored_mask, UV_OVERLAP_MIRRORED_RGBA),
    ):
        if not mask.any():
            continue
        tint = np.array(colour[:3], dtype=np.float32)
        mixed = out[mask][:, :3].astype(np.float32) * (1.0 - a) + tint * a
        out[mask, :3] = np.clip(np.round(mixed), 0, 255).astype(np.uint8)
    return out
