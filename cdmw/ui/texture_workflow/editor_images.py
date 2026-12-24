from __future__ import annotations

"""Image helpers for the standalone Textures UI."""

from typing import Optional

import numpy as np
from PySide6.QtGui import QImage

from cdmw.domain.textures.editor_selection_masks import build_texture_editor_selection_mask
from cdmw.models import TextureEditorDocument


def _rgba_array_to_qimage(array: np.ndarray, *, copy: bool = True) -> QImage:
    rgba = np.ascontiguousarray(array, dtype=np.uint8)
    height, width = rgba.shape[:2]
    image = QImage(rgba.data, width, height, width * 4, QImage.Format_RGBA8888)
    return image.copy() if copy else image


def texture_editor_quick_mask_overlay_image(document: TextureEditorDocument) -> Optional[QImage]:
    if not document.quick_mask_enabled:
        return None
    quick_mask = build_texture_editor_selection_mask(document.width, document.height, document.selection)
    if quick_mask is None or not np.any(quick_mask > 0):
        return None
    overlay = np.zeros((document.height, document.width, 4), dtype=np.uint8)
    overlay[..., 0] = 235
    overlay[..., 1] = 70
    overlay[..., 2] = 90
    overlay[..., 3] = np.clip(np.round(quick_mask.astype(np.float32) * 0.32), 0.0, 255.0).astype(np.uint8)
    return _rgba_array_to_qimage(overlay)


def texture_editor_layer_thumbnail_preview_pixels(pixels: Optional[np.ndarray]) -> Optional[np.ndarray]:
    if pixels is None or pixels.size == 0:
        return None
    # The painted area's bounds from which rows and columns hold any alpha. np.where
    # built two index arrays of every painted pixel (256 MB for a full 4096 x 4096
    # layer) on the window thread at each layer-list refresh.
    alpha = pixels[..., 3]
    rows = np.flatnonzero(alpha.any(axis=1))
    if rows.size == 0:
        return pixels
    y0, y1 = int(rows[0]), int(rows[-1]) + 1
    columns = np.flatnonzero(alpha[y0:y1].any(axis=0))
    x0, x1 = int(columns[0]), int(columns[-1]) + 1
    return pixels[y0:y1, x0:x1]


__all__ = [
    "_rgba_array_to_qimage",
    "texture_editor_layer_thumbnail_preview_pixels",
    "texture_editor_quick_mask_overlay_image",
]
