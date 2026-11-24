"""Two-way role-mapped texture sync on the Blender side.

Send: the role images of each tagged Part go out as PNGs, normal maps in
DirectX (`core.textures`). Receive: a `texture_update` replaces the pixels of
the same image datablocks in place, so materials, UVs and the mesh stay as
they are (texture-only reload).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Mapping

import bpy
import numpy as np

from .core import protocol, textures as rules

SPACE_PROP = "cdmw_normal_space"


def _linked_image(socket):
    """The image feeding `socket`, through the bridge's flip or the importer's separate nodes."""

    seen = set()
    stack = [socket]
    while stack:
        current = stack.pop()
        for link in getattr(current, "links", ()):
            node = link.from_node
            if node in seen:
                continue
            seen.add(node)
            if node.type == "TEX_IMAGE" and node.image is not None:
                return node.image
            stack.extend(node.inputs)
    return None


def role_images(obj) -> dict[str, Any]:
    """{bridge role: image} for one Part's first material."""

    for slot in obj.material_slots:
        material = slot.material
        if material is None or not material.use_nodes:
            continue
        shader = next((n for n in material.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if shader is None:
            continue
        found = {}
        for role, socket in (("albedo", "Base Color"), ("roughness_metallic", "Roughness"),
                             ("emissive", "Emission Color"), ("normal", "Normal")):
            if socket in shader.inputs:
                image = _linked_image(shader.inputs[socket])
                if image is not None:
                    found[role] = image
        return found
    return {}


def mark_sources(objects: Iterable) -> None:
    """Images that arrived from CDMW keep DirectX normals (their flip is in the node graph)."""

    for obj in objects:
        for role, image in role_images(obj).items():
            image[SPACE_PROP] = rules.DIRECTX
            image["cdmw_pixels_hash"] = _hash(image)


def _hash(image) -> str:
    import hashlib

    pixels = np.empty(len(image.pixels), dtype=np.float32)
    image.pixels.foreach_get(pixels)
    return hashlib.sha256(pixels.tobytes()).hexdigest()


def _rgba8(image) -> tuple[bytes, int, int]:
    width, height = image.size
    pixels = np.empty(width * height * 4, dtype=np.float32)
    image.pixels.foreach_get(pixels)
    data = (np.clip(pixels, 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8)
    # Blender stores rows bottom-up; PNG files are top-down.
    data = data.reshape(height, width, 4)[::-1].tobytes()
    return data, width, height


def _write_png(path: Path, data: bytes, width: int, height: int) -> None:
    image = bpy.data.images.new("cdmw_export", width=width, height=height, alpha=True)
    try:
        flat = np.frombuffer(data, dtype=np.uint8).reshape(height, width, 4)[::-1].reshape(-1)
        image.pixels.foreach_set(flat.astype(np.float32) / 255.0)
        image.filepath_raw = str(path)
        image.file_format = "PNG"
        image.save()
    finally:
        bpy.data.images.remove(image)


def export_role_textures(session, folder: Path, parts: Iterable) -> list[dict[str, Any]]:
    """PNG refs for every changed role image of the tagged Parts; normals go to DirectX."""

    refs = []
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for obj in parts:
        for role, image in role_images(obj).items():
            if image.get("cdmw_pixels_hash") == _hash(image):
                continue  # unchanged since CDMW sent it
            data, width, height = _rgba8(image)
            space = str(image.get(SPACE_PROP, rules.OPENGL))
            data = rules.to_space(data, role, space, rules.DIRECTX)
            target = folder / f"{obj['cdmw_asset_id']}-{int(obj['cdmw_part_index'])}-{role}.png"
            _write_png(target, data, width, height)
            refs.append(protocol.file_ref(session.root, target, role="texture", texture_role=role,
                                          asset_id=str(obj["cdmw_asset_id"]), part_index=int(obj["cdmw_part_index"]),
                                          normal_space=rules.DIRECTX))
    return refs


def apply_texture_update(session, body: Mapping[str, Any]) -> list[str]:
    """Replace role images' pixels in place from CDMW's PNGs (always DirectX normals)."""

    from . import blender_io

    parts = {(str(o["cdmw_asset_id"]), int(o["cdmw_part_index"])): o for o in blender_io.tagged_parts(session.link_id)}
    updated = []
    for ref in body.get("files", ()):
        if ref.get("role") != "texture":
            continue
        obj = parts.get((str(ref.get("asset_id")), int(ref.get("part_index", -1))))
        role = str(ref.get("texture_role", ""))
        image = role_images(obj).get(role) if obj is not None else None
        if image is None:
            continue
        path = protocol.resolve_payload(session.root, ref)
        incoming = bpy.data.images.load(str(path), check_existing=False)
        try:
            width, height = incoming.size
            if tuple(image.size) != (width, height):
                image.scale(width, height)
            pixels = np.empty(width * height * 4, dtype=np.float32)
            incoming.pixels.foreach_get(pixels)
            image.pixels.foreach_set(pixels)
            image.update()
            if image.packed_file is not None:
                image.pack()
            image[SPACE_PROP] = rules.DIRECTX
            image["cdmw_pixels_hash"] = _hash(image)
            updated.append(f"{obj.name}:{role}")
        finally:
            bpy.data.images.remove(incoming)
    session.last_textures = updated
    return updated


__all__ = ["apply_texture_update", "export_role_textures", "mark_sources", "role_images"]
