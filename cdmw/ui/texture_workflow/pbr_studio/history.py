"""Undo steps of PBR Studio that keep only what a change touched.

A full copy of a 2048 px texture set is several hundred megabytes. A change to the layers
keeps the old layer list, which shares its pixels with the current one, and a stroke keeps
the tiles it painted over. Both rely on undo and redo running strictly in order: pixels
that a stroke changed are always put back before an older layer list is shown again.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Dict, Iterable, Optional, Sequence, Tuple

import numpy as np

from cdmw.domain.textures.texture_set import TextureSetDocument, TextureSetLayer

_TILE = 128


def _copy_layer(layer: TextureSetLayer, *, pixels: bool) -> TextureSetLayer:
    return replace(
        layer,
        channel_blend_modes=dict(layer.channel_blend_modes),
        fill_values={name: tuple(value) for name, value in layer.fill_values.items()},
        channel_pixels={name: array.copy() if pixels else array for name, array in layer.channel_pixels.items()},
        mask=layer.mask.copy() if pixels and layer.mask is not None else layer.mask,
    )


def snapshot_document(doc: TextureSetDocument) -> TextureSetDocument:
    """An undo step for a change to the layers or the maps; shares every pixel with ``doc``."""
    return replace(
        doc,
        base_channels=dict(doc.base_channels),
        source_maps=dict(doc.source_maps),
        source_paths=dict(doc.source_paths),
        layers=[_copy_layer(layer, pixels=False) for layer in doc.layers],
    )


def clone_document(doc: TextureSetDocument) -> TextureSetDocument:
    """A copy that painting cannot change, for a worker thread. The maps are never written to."""
    clone = snapshot_document(doc)
    clone.layers = [_copy_layer(layer, pixels=True) for layer in doc.layers]
    return clone


@dataclass(slots=True)
class StrokeEdit:
    """What one brush stroke replaced. ``swap`` undoes it, and swapping again redoes it."""

    layer_id: str
    enabled_channels: frozenset[str]
    #: Set when the stroke made its own layer: undo takes the whole layer away.
    new_layer: Optional[TextureSetLayer] = None
    #: Channels the stroke painted first, whose pixels undo takes away.
    new_channels: Dict[str, Optional[np.ndarray]] = field(default_factory=dict)
    tiles: Dict[Tuple[str, int, int], np.ndarray] = field(default_factory=dict)

    def remember(self, channel: str, pixels: np.ndarray, x0: int, y0: int, x1: int, y1: int) -> None:
        """Keep the tiles below [x0, x1) x [y0, y1) before they are painted for the first time."""
        if self.new_layer is not None or channel in self.new_channels:
            return
        for row in range(y0 // _TILE, (y1 - 1) // _TILE + 1):
            for column in range(x0 // _TILE, (x1 - 1) // _TILE + 1):
                key = (channel, row, column)
                if key not in self.tiles:
                    self.tiles[key] = pixels[_tile_slice(row, column)].copy()

    def swap(self, doc: TextureSetDocument) -> None:
        if self.new_layer is not None:
            present = [layer for layer in doc.layers if layer.layer_id != self.layer_id]
            if len(present) == len(doc.layers):
                doc.layers.append(self.new_layer)
            else:
                self.new_layer = next(layer for layer in doc.layers if layer.layer_id == self.layer_id)
                doc.layers[:] = present
            return
        layer = next((item for item in doc.layers if item.layer_id == self.layer_id), None)
        if layer is None:
            return
        layer.enabled_channels, self.enabled_channels = self.enabled_channels, layer.enabled_channels
        for (channel, row, column), kept in self.tiles.items():
            target = layer.channel_pixels[channel][_tile_slice(row, column)]
            painted = target.copy()
            target[...] = kept
            kept[...] = painted
        for channel, held in self.new_channels.items():
            if held is None:
                self.new_channels[channel] = layer.channel_pixels.pop(channel, None)
            else:
                layer.channel_pixels[channel] = held
                self.new_channels[channel] = None

    def arrays(self) -> Iterable[np.ndarray]:
        yield from self.tiles.values()
        yield from (held for held in self.new_channels.values() if held is not None)
        if self.new_layer is not None:
            yield from self.new_layer.channel_pixels.values()


def _tile_slice(row: int, column: int):
    return np.s_[row * _TILE:(row + 1) * _TILE, column * _TILE:(column + 1) * _TILE]


def _document_arrays(doc: TextureSetDocument) -> Iterable[np.ndarray]:
    yield from doc.base_channels.values()
    yield from doc.source_maps.values()
    for layer in doc.layers:
        yield from layer.channel_pixels.values()
        if layer.mask is not None:
            yield layer.mask


HistoryEntry = TextureSetDocument | StrokeEdit


def history_bytes(entries: Sequence[HistoryEntry], current: TextureSetDocument) -> int:
    """Memory the entries hold on top of the current document."""

    def owner(array: np.ndarray) -> np.ndarray:
        return array.base if isinstance(array.base, np.ndarray) else array

    seen = {id(owner(array)) for array in _document_arrays(current)}
    total = 0
    for entry in entries:
        for array in entry.arrays() if isinstance(entry, StrokeEdit) else _document_arrays(entry):
            array = owner(array)
            if id(array) not in seen:
                seen.add(id(array))
                total += array.nbytes
    return total


__all__ = ["HistoryEntry", "StrokeEdit", "clone_document", "history_bytes", "snapshot_document"]
