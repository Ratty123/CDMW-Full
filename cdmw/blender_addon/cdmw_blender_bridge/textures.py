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
    """{bridge role: image} across one Part's material slots."""

    found: dict[str, Any] = {}
    for slot in obj.material_slots:
        material = slot.material
        if material is None or not material.use_nodes:
            continue
        shader = next((n for n in material.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if shader is None:
            continue
        for role, sockets in (
            ("albedo", ("Base Color",)),
            ("roughness_metallic", ("Roughness", "Metallic")),
            ("emissive", ("Emission Color",)),
            ("normal", ("Normal",)),
            ("alpha_cutout", ("Alpha",)),
        ):
            if role in found:
                continue
            for socket in sockets:
                if socket not in shader.inputs:
                    continue
                image = _linked_image(shader.inputs[socket])
                if image is None:
                    continue
                if role == "alpha_cutout" and image is found.get("albedo"):
                    # glTF wires the same RGBA image's Alpha to Principled Alpha on MASK/BLEND;
                    # albedo already carries its alpha channel.
                    continue
                found[role] = image
                break
    return found


def mark_sources(objects: Iterable, *, hash_cache: dict[int, str] | None = None) -> None:
    """Record initial pixel hashes, normal space, and baked-preview origin markers."""

    from . import blender_io

    seen = hash_cache if hash_cache is not None else {}
    for obj in objects:
        roles = role_images(obj)
        if not roles:
            continue
        baked_albedo_ids: set[int] = set()
        for slot in getattr(obj, "material_slots", ()) or ():
            mat = getattr(slot, "material", None)
            prov = blender_io.material_provenance_of(mat)
            if not (prov and prov.get("baked_preview")):
                continue
            if not getattr(mat, "use_nodes", False) or getattr(mat, "node_tree", None) is None:
                continue
            shader = next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
            if shader is not None and "Base Color" in shader.inputs:
                img = _linked_image(shader.inputs["Base Color"])
                if img is not None:
                    baked_albedo_ids.add(id(img))
        has_flip = blender_io.has_normal_flip(obj) if "normal" in roles else False
        for role, image in roles.items():
            image[SPACE_PROP] = (rules.DIRECTX if has_flip else rules.OPENGL) if role == "normal" else rules.DIRECTX
            img_id = id(image)
            digest = seen.get(img_id)
            if digest is None:
                digest = _hash(image)
                seen[img_id] = digest
            image["cdmw_pixels_hash"] = digest
            if role == "albedo" and img_id in baked_albedo_ids and digest:
                image["cdmw_baked_preview"] = True
                image["cdmw_baked_albedo_hash"] = digest


def refresh_pixel_hashes(objects: Iterable) -> None:
    """Update stored pixel hashes after CDMW applies a texture return."""

    seen: dict[int, str] = {}
    for obj in objects:
        for _role, image in role_images(obj).items():
            img_id = id(image)
            digest = seen.get(img_id)
            if digest is None:
                digest = _hash(image)
                seen[img_id] = digest
            image["cdmw_pixels_hash"] = digest


def has_changed_textures(objects: Iterable) -> bool:
    """True when any Part role image differs from its last synced pixel hash."""

    for obj in objects:
        for _role, image in role_images(obj).items():
            if tuple(image.size) == (0, 0) or len(image.pixels) == 0:
                continue
            current = _hash(image)
            if current and image.get("cdmw_pixels_hash") != current:
                return True
    return False


def _hash(image) -> str:
    import hashlib

    total = len(image.pixels)
    if total <= 0:
        return ""
    pixels = np.empty(total, dtype=np.float32)
    image.pixels.foreach_get(pixels)
    return hashlib.sha256(memoryview(pixels)).hexdigest()


def _linear_to_srgb_array(linear: np.ndarray) -> np.ndarray:
    c = np.clip(linear, 0.0, 1.0)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * np.power(c, 1.0 / 2.4) - 0.055)


def _rgba8(image, role: str = "") -> tuple[bytes, int, int]:
    width, height = int(image.size[0]), int(image.size[1])
    if width <= 0 or height <= 0:
        raise ValueError(f"Image {getattr(image, 'name', '')} has zero size.")
    pixels = np.empty(width * height * 4, dtype=np.float32)
    image.pixels.foreach_get(pixels)
    if getattr(image, "is_float", False) and role in {"albedo", "emissive"}:
        reshaped = pixels.reshape(height, width, 4).copy()
        reshaped[..., :3] = _linear_to_srgb_array(reshaped[..., :3])
        pixels = reshaped.reshape(-1)
    data = (np.clip(pixels, 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8)
    # Blender stores rows bottom-up; PNG files are top-down.
    data = data.reshape(height, width, 4)[::-1].tobytes()
    return data, width, height


def _write_png(path: Path, data: bytes, width: int, height: int, *, is_color: bool = True) -> None:
    image = bpy.data.images.new("cdmw_export", width=width, height=height, alpha=True)
    try:
        try:
            image.colorspace_settings.name = "sRGB" if is_color else "Non-Color"
        except (AttributeError, TypeError):
            pass
        flat = np.frombuffer(data, dtype=np.uint8).reshape(height, width, 4)[::-1].reshape(-1)
        image.pixels.foreach_set(flat.astype(np.float32) / 255.0)
        image.filepath_raw = str(path)
        image.file_format = "PNG"
        image.save()
    finally:
        bpy.data.images.remove(image)


def export_role_textures(
    session,
    folder: Path,
    parts: Iterable,
    *,
    warnings_out: list[str] | None = None,
) -> list[dict[str, Any]]:
    """PNG refs for every changed role image of the tagged Parts; normals go to DirectX."""

    refs = []
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for obj in parts:
        for role, image in role_images(obj).items():
            if tuple(image.size) == (0, 0) or len(image.pixels) == 0:
                continue
            current_hash = _hash(image)
            if not current_hash or image.get("cdmw_pixels_hash") == current_hash:
                continue  # unchanged since CDMW sent it
            baked_modified = False
            if role == "albedo" and image.get("cdmw_baked_preview"):
                if image.get("cdmw_baked_albedo_hash") == current_hash:
                    if warnings_out is not None:
                        warnings_out.append(
                            f"{obj.name}: skipped unmodified baked preview albedo to preserve native layered shader and dye masks."
                        )
                    continue
                baked_modified = True
                if warnings_out is not None:
                    warnings_out.append(
                        f"{obj.name}: painted over a baked layered preview; importing this albedo overwrites the game's layered dyeable shader with a flat texture."
                    )
            data, width, height = _rgba8(image, role=role)
            space = str(image.get(SPACE_PROP, rules.OPENGL))
            data = rules.to_space(data, role, space, rules.DIRECTX)
            target = folder / f"{obj['cdmw_asset_id']}-{int(obj['cdmw_part_index'])}-{role}.png"
            _write_png(target, data, width, height, is_color=role in {"albedo", "emissive"})
            ref = protocol.file_ref(
                session.root,
                target,
                role="texture",
                texture_role=role,
                asset_id=str(obj["cdmw_asset_id"]),
                part_index=int(obj["cdmw_part_index"]),
                normal_space=rules.DIRECTX,
            )
            if baked_modified:
                ref["baked_preview_modified"] = True
            refs.append(ref)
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
            try:
                incoming.colorspace_settings.name = image.colorspace_settings.name
            except (AttributeError, TypeError):
                pass
            width, height = incoming.size
            if tuple(image.size) != (width, height):
                image.scale(width, height)
            pixels = np.empty(width * height * 4, dtype=np.float32)
            incoming.pixels.foreach_get(pixels)
            target_space = rules.DIRECTX
            if role == "normal" and obj is not None:
                target_space = rules.DIRECTX if blender_io.has_normal_flip(obj) else rules.OPENGL
                if target_space == rules.OPENGL:
                    pixels[1::4] = 1.0 - pixels[1::4]
            image.pixels.foreach_set(pixels)
            image.update()
            if image.packed_file is not None:
                image.pack()
            image[SPACE_PROP] = target_space
            image["cdmw_pixels_hash"] = _hash(image)
            updated.append(f"{obj.name}:{role}")
        finally:
            bpy.data.images.remove(incoming)
    session.last_textures = updated
    return updated


__all__ = [
    "apply_texture_update",
    "export_role_textures",
    "has_changed_textures",
    "mark_sources",
    "refresh_pixel_hashes",
    "role_images",
]
