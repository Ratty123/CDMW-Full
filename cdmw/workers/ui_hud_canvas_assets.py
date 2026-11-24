"""Sprites and fonts for the HUD Canvas, loaded lazily off the UI thread.

`load_canvas_assets` runs inside the studio's `UiHudTaskRunner` (channel
``"canvas-assets"``), so a newer request cancels an older one and a stale result is
dropped. It reads only what the canvas draws:

- one representative sprite per HUD component, taken from the game's own files: the
  first ``textureid(...)`` (``background-image``/``mask-image``) in a rule that names the
  component, or else in a rule for one of the classes the component's elements carry in
  its compiled layout (`ui/bin__/<view>*.uibinary`, read with the layout codec);
- each atlas texture that holds one of those sprites, decoded once (mip 0) by the
  injected `decode` callable, then cropped to the sprite's rectangle;
- the interface font file the canvas labels use.

Results are plain ``(height, width, 4)`` uint8 arrays and bytes: the canvas makes its
`QImage`s and registers the font on the GUI thread. Every stage checks `stop` and
returns early when the request was superseded or the tab is closing.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Mapping, Optional

__all__ = ["CanvasAssets", "default_decode", "load_canvas_assets", "pick_sprites"]

LABEL_FONT = "ui/fonts/basefont_eng.ttf"
MAX_SPRITE_SIDE = 1024


@dataclass
class CanvasAssets:
    sprites: dict = field(default_factory=dict)       # target id -> (h, w, 4) uint8 array
    names: dict = field(default_factory=dict)         # target id -> sprite name
    font: bytes = b""
    problems: list = field(default_factory=list)
    cancelled: bool = False


def _usable(sprite) -> bool:
    return (sprite is not None and not sprite.whole_texture and 16 <= sprite.rect[2] <= MAX_SPRITE_SIDE
            and 16 <= sprite.rect[3] <= MAX_SPRITE_SIDE)


def _first_sprite(document, matches, index):
    from cdmw.domain.ui_hud.atlas import find_sprite, textureid_names

    for path, _occurrences, block in document.walk():
        if not matches(path):
            continue
        for name in textureid_names(block.text()):
            sprite = find_sprite(index, name)
            if _usable(sprite):
                return sprite
    return None


def _element_classes(layouts, selector: str) -> list:
    """Classes of the element `selector` names and of everything inside it, in tree order."""

    from cdmw.core.uibinary_codec import iter_nodes

    token = selector[1:]
    for document in layouts:
        for _path, node in iter_nodes(document):
            if (selector.startswith(".") and token in node["classes"]) or (selector.startswith("#")
                                                                            and node["id"] == token):
                classes: list = []
                stack = [node]
                while stack:
                    current = stack.pop(0)
                    classes += [name for name in current["classes"] if name not in classes]
                    stack[0:0] = [child for child in current.get("children") or () if child is not None]
                return classes
    return []


def pick_sprites(targets: Iterable, documents: Mapping[str, object], index: Mapping[str, object],
                 layouts: Optional[Callable[[str], list]] = None) -> dict:
    """target id -> a representative atlas sprite named by the game's own stylesheet."""

    chosen = {}
    for target in targets:
        document = documents.get(target.file)
        if document is None:
            continue
        token = target.selector
        sprite = _first_sprite(document, lambda path: any(token in part for part in path), index)
        if sprite is None and layouts is not None:
            for name in _element_classes(layouts(target.view), target.selector):
                pattern = re.compile(r"\." + re.escape(name) + r"(?![\w-])")
                sprite = _first_sprite(document, lambda path, p=pattern: bool(p.search(path[-1])), index)
                if sprite is not None:
                    break
        if sprite is not None:
            chosen[target.id] = sprite
    return chosen


def default_decode(dds: bytes, name: str, stop: threading.Event):
    """Decode DDS bytes with the bundled DirectXTex helper (None when it is unavailable)."""

    from cdmw.app.app_folder import workspace_folder
    from cdmw.core.atomic_file import atomic_write_bytes
    from cdmw.core.texture_native_rgba import decode_dds_rgba8_with_directxtex

    target = workspace_folder() / "ui_hud_studio" / "canvas" / Path(name).name
    if not target.is_file() or target.stat().st_size != len(dds):
        atomic_write_bytes(target, dds)
    return decode_dds_rgba8_with_directxtex(target, stop_event=stop)


def _crop(pixels, rect):
    x, y, w, h = rect
    height, width = pixels.shape[:2]
    if x < 0 or y < 0 or x + w > width or y + h > height:
        return None
    return pixels[y:y + h, x:x + w].copy()


def load_canvas_assets(index, targets, documents: Mapping[str, object], stop: threading.Event, *,
                       decode: Optional[Callable] = None, atlases=None) -> CanvasAssets:
    from cdmw.domain.ui_hud.atlas import sprite_index
    from cdmw.services.ui_hud_resources import load_atlases

    decode = decode or default_decode
    assets = CanvasAssets()
    targets = list(targets)
    if atlases is None:
        atlases = load_atlases(index, stop_event=stop).documents
    if stop.is_set():
        assets.cancelled = True
        return assets
    cache: dict[str, list] = {}

    def layouts(view: str) -> list:
        from cdmw.core.uibinary_codec import UiBinaryError, decode_uibinary

        if view not in cache:
            found = []
            for path in index.uibinary_paths:
                if stop.is_set():
                    break
                if path.rsplit("/", 1)[-1].startswith(view):
                    try:
                        found.append(decode_uibinary(index.read(path)))
                    except UiBinaryError as exc:
                        assets.problems.append(f"{path}: {exc}")
            cache[view] = found
        return cache[view]

    chosen = pick_sprites(targets, documents, sprite_index(atlases), layouts)
    by_texture: dict[str, list] = {}
    for target_id, sprite in chosen.items():
        by_texture.setdefault(sprite.dds_path, []).append((target_id, sprite))
    for dds_path, wanted in by_texture.items():
        if stop.is_set():
            assets.cancelled = True
            return assets
        if not index.has(dds_path):
            assets.problems.append(f"{dds_path} is not shipped")
            continue
        try:
            pixels = decode(index.read(dds_path), dds_path, stop)
        except Exception as exc:  # noqa: BLE001 - a failed sprite only leaves a plain box
            assets.problems.append(f"{dds_path}: {exc}")
            continue
        if pixels is None:
            assets.problems.append(f"{dds_path} could not be decoded here")
            continue
        for target_id, sprite in wanted:
            crop = _crop(pixels, sprite.rect)
            if crop is None:
                assets.problems.append(f"{sprite.name} lies outside {dds_path}")
                continue
            assets.sprites[target_id] = crop
            assets.names[target_id] = sprite.name
    if stop.is_set():
        assets.cancelled = True
        return assets
    if index.has(LABEL_FONT):
        assets.font = index.read(LABEL_FONT)
    return assets
