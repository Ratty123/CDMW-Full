"""Resolve and decode the entire texture part of a return before committing the mesh."""

from __future__ import annotations

import hashlib
import tempfile
import uuid
import zlib
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image

from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.domain.textures.original_output import check_texture_editable
from cdmw.services.mesh_live_texture_output import LiveTextureSource

CHANNELS = {
    "albedo": {"base", "base_color", "basecolor", "albedo", "diffuse"},
    "normal": {"normal"},
    "roughness_metallic": {"material", "roughness_metallic"},
    "emissive": {"emissive"},
    "alpha_cutout": {"alpha", "opacity"},
}


@dataclass(frozen=True, slots=True)
class TextureChange:
    document: str
    sha: str
    source: LiveTextureSource
    before: bytes
    after: bytes
    was_edited: bool
    in_renderer: bool
    change_id: str = field(default_factory=lambda: uuid.uuid4().hex)


def _original_pixels(path, size, stop_event):
    from cdmw.core.texture_native import decode_dds_preview_with_directxtex

    # Pillow reads raw and common BC formats. Use the same native decoder as
    # the editor for DDS variants Pillow cannot open.
    try:
        with Image.open(path) as image:
            pixels = np.array(image.convert("RGBA"))
    except (OSError, ValueError, NotImplementedError):
        with tempfile.TemporaryDirectory(prefix="cdmw-bridge-") as root:
            png = Path(root) / "original.png"
            if not decode_dds_preview_with_directxtex(path, png, max_dimension=0, stop_event=stop_event):
                raise ValueError(f"Could not decode {path.name} for texture Undo.")
            with Image.open(png) as image:
                pixels = np.array(image.convert("RGBA"))
    if pixels.shape[:2] != size[::-1]:
        raise ValueError(f"{path.name} no longer matches the original texture size.")
    return pixels


def prepare_texture_batch(rows, context, stop_event=None):
    """Build immutable, reversible pixel changes using only captured document inputs."""
    if not rows:
        return ()
    if context is None:
        raise ValueError("The mesh document is unavailable. Reopen it before applying Blender textures.")
    document, groups, current = context
    changes = {}
    for item in rows:
        raise_if_cancelled(stop_event, "Blender texture import cancelled.")
        role = item["key"].rsplit(":", 1)[1]
        part = item["source_part_index"]
        group = groups.get(part)
        candidates = {
            (row.source_sha256.lower(), row.game_path.casefold()): row
            for row in getattr(group, "rows", ())
            if row.role.casefold() in CHANNELS[role] and row.source_sha256 and row.decoded_path
        }
        if len(candidates) != 1:
            raise ValueError(f"Part {part + 1} needs one {role} texture. Found {len(candidates)}. "
                             "Check its material assignment or resend without that map.")
        (sha, _), row = next(iter(candidates.items()))
        path = Path(row.decoded_path)
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != sha:
                raise ValueError(f"{path.name} changed since the mesh loaded. Reload it before applying.")
        original = check_texture_editable(path)
        size = original.width, original.height
        users = tuple(g.group_heading for g in groups.values()
                      if any(r.source_sha256.lower() == sha for r in g.rows))
        source = LiveTextureSource(game_path=row.game_path, original=original, users=users, role=row.role)
        if sha in current:
            captured = current[sha]
            width, height, pixels = captured() if callable(captured) else captured
            if (width, height) != size:
                raise ValueError(f"Restore {path.name} to its original size before applying.")
            before = np.frombuffer(pixels, dtype=np.uint8).reshape(height, width, 4)
        else:
            before = _original_pixels(path, size, stop_event)
        with Image.open(item["path"], formats=["PNG"]) as image:
            image = image.convert("RGBA")
            if role == "roughness_metallic":
                from .materials import material_from_gltf, material_layout

                after = material_from_gltf(np.asarray(image), before, material_layout(item["part"]))
            else:
                if image.size != size:
                    if role in {"normal", "alpha_cutout"}:
                        # Alpha is an independent plane on data maps. RGBA
                        # resizing would erase the vector or mask where A is 0.
                        image = Image.merge("RGBA", [
                            image.getchannel(band).resize(size, Image.Resampling.LANCZOS)
                            for band in "RGBA"
                        ])
                    else:
                        image = image.resize(size, Image.Resampling.LANCZOS)
                after = np.asarray(image)
        packed = zlib.compress(after.tobytes(), 1)
        if sha in changes:
            previous = changes[sha]
            if previous.after != packed or previous.source.game_path.casefold() != row.game_path.casefold():
                raise ValueError(f"Conflicting Blender edits target a shared texture ({path.name}).")
            continue
        changes[sha] = TextureChange(
            document, sha, source, zlib.compress(before.tobytes(), 1), packed, sha in current,
            any(r.in_renderer for g in groups.values() for r in g.rows if r.source_sha256.lower() == sha),
        )
    return tuple(changes.values())
