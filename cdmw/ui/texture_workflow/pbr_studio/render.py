"""Turns a PBR Studio texture set into the picture on the canvas, whole or one region of it."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Mapping, Optional, Tuple

import numpy as np

from cdmw.domain.textures.texture_set import TextureSetDocument, composite_texture_set
from cdmw.domain.textures.uv_wireframe_and_dilation import UvOverlapResult, blend_uv_overlap_tint

#: (x0, y0, x1, y1) in texels, the ends not included.
Region = Tuple[int, int, int, int]

#: Every step of the picture works texel by texel, so it can be made in tiles: tiles that a
#: layer does not touch cost nothing, and NumPy runs several of them at the same time.
_TILE = 256
_WORKERS = 4

_SRGB_TO_LINEAR = np.power(np.arange(256, dtype=np.float32) / np.float32(255.0), np.float32(2.2))
_LINEAR_TO_SRGB = np.round(
    np.power(np.arange(65536, dtype=np.float32) / np.float32(65535.0), np.float32(1.0 / 2.2)) * 255.0
).astype(np.uint8)


def merge_regions(first: Optional[Region], second: Optional[Region]) -> Optional[Region]:
    if first is None or second is None:
        return first or second
    return (min(first[0], second[0]), min(first[1], second[1]), max(first[2], second[2]), max(first[3], second[3]))


def _region_document(doc: TextureSetDocument, region: Region) -> TextureSetDocument:
    """The same texture set cut down to one region; its arrays are views, not copies."""
    x0, y0, x1, y1 = region
    cut = np.s_[y0:y1, x0:x1]
    return replace(
        doc,
        width=x1 - x0,
        height=y1 - y0,
        base_channels={name: array[cut] for name, array in doc.base_channels.items()},
        source_maps={},
        layers=[
            replace(
                layer,
                channel_pixels={name: array[cut] for name, array in layer.channel_pixels.items()},
                mask=None if layer.mask is None else layer.mask[cut],
            )
            for layer in doc.layers
        ],
    )


def _shaded_preview(composited: Mapping[str, np.ndarray], width: int, height: int, *, normal_y_inverted: bool) -> np.ndarray:
    base_u8 = composited.get("base_color")
    if base_u8 is None:
        return np.full((height, width, 4), 128, dtype=np.uint8)
    albedo = _SRGB_TO_LINEAR[base_u8[..., :3]]

    def scalar(name: str, default: float) -> np.ndarray:
        if name in composited:
            return composited[name].astype(np.float32) / np.float32(255.0)
        return np.full((height, width), default, dtype=np.float32)

    rough, metal, ao = scalar("roughness", 0.5), scalar("metalness", 0.0), scalar("ao", 1.0)
    if "normal" in composited:
        nrm = composited["normal"][..., :3].astype(np.float32) / np.float32(127.5) - np.float32(1.0)
        if normal_y_inverted:
            nrm[..., 1] = -nrm[..., 1]
        nlen = np.linalg.norm(nrm, axis=-1, keepdims=True)
        nrm = np.where(nlen > 1e-5, nrm / np.where(nlen > 1e-5, nlen, 1.0), np.array([0.0, 0.0, 1.0], dtype=np.float32))
    else:
        nrm = np.zeros((height, width, 3), dtype=np.float32)
        nrm[..., 2] = 1.0

    l_dir = np.array([0.45, 0.35, 0.82], dtype=np.float32)
    l_dir /= np.linalg.norm(l_dir)
    h_dir = l_dir + np.array([0.0, 0.0, 1.0], dtype=np.float32)
    h_dir /= np.linalg.norm(h_dir)

    ndotl = np.clip(nrm @ l_dir, 0.0, 1.0)
    ndoth = np.clip(nrm @ h_dir, 0.0, 1.0)
    spec_power = np.clip(2.0 / np.maximum(0.06, rough * rough) - 2.0, 4.0, 180.0)
    f0 = 0.04 * (1.0 - metal[..., None]) + albedo * metal[..., None]
    diffuse_weight = (1.0 - metal) * np.float32(0.85)
    diffuse = albedo * diffuse_weight[..., None] * (ndotl * 0.92 + 0.16 * ao)[..., None]
    spec_lobe = (np.power(ndoth, spec_power) * ((spec_power + 2.0) / 16.0) * ndotl)[..., None]
    linear = diffuse + f0 * spec_lobe + albedo * metal[..., None] * (0.14 * ao)[..., None]

    out = np.empty((height, width, 4), dtype=np.uint8)
    out[..., :3] = _LINEAR_TO_SRGB[(np.clip(linear, 0.0, 1.0) * np.float32(65535.0)).astype(np.uint16)]
    out[..., 3] = base_u8[..., 3]
    return out


def _render_tile(
    doc: TextureSetDocument,
    view: str,
    region: Region,
    *,
    normal_y_inverted: bool,
    wireframe: Optional[np.ndarray],
    overlap: Optional[UvOverlapResult],
) -> np.ndarray:
    x0, y0, x1, y1 = region
    cut = np.s_[y0:y1, x0:x1]
    composited = composite_texture_set(_region_document(doc, region))
    if view != "pbr_preview" and view in composited:
        channel = composited[view]
        out = channel if channel.ndim == 3 else np.dstack([channel, channel, channel, np.full_like(channel, 255)])
    else:
        out = _shaded_preview(composited, x1 - x0, y1 - y0, normal_y_inverted=normal_y_inverted)
    if wireframe is not None:
        lines = wireframe[cut]
        alpha = lines[..., 3:4].astype(np.float32) / np.float32(255.0)
        blended = out[..., :3].astype(np.float32) * (1.0 - alpha) + lines[..., :3].astype(np.float32) * alpha
        out[..., :3] = np.clip(np.round(blended), 0, 255).astype(np.uint8)
    if overlap is not None:
        out = blend_uv_overlap_tint(out, replace(overlap, counts=overlap.counts[cut], windings=overlap.windings[cut]))
    return out


def render_view(
    doc: TextureSetDocument,
    view: str,
    *,
    region: Optional[Region] = None,
    normal_y_inverted: bool = False,
    wireframe: Optional[np.ndarray] = None,
    overlap: Optional[UvOverlapResult] = None,
) -> np.ndarray:
    """One channel, or the shaded preview, as uint8 RGBA: the whole texture or only ``region``."""
    left, top, right, bottom = region or (0, 0, doc.width, doc.height)
    if overlap is not None and overlap.counts.shape != (doc.height, doc.width):
        overlap = None
    out = np.empty((bottom - top, right - left, 4), dtype=np.uint8)
    tiles = [
        (x, y, min(right, x + _TILE), min(bottom, y + _TILE))
        for y in range(top, bottom, _TILE)
        for x in range(left, right, _TILE)
    ]

    def make(tile: Region) -> None:
        out[tile[1] - top:tile[3] - top, tile[0] - left:tile[2] - left] = _render_tile(
            doc, view, tile, normal_y_inverted=normal_y_inverted, wireframe=wireframe, overlap=overlap
        )

    if len(tiles) == 1:
        make(tiles[0])
    else:
        with ThreadPoolExecutor(max_workers=_WORKERS, thread_name_prefix="pbr-studio-render") as pool:
            list(pool.map(make, tiles))
    return out


__all__ = ["Region", "merge_regions", "render_view"]
