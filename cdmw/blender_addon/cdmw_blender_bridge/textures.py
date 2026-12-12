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

from . import material_factors
from .core import protocol, textures as rules

SPACE_PROP = "cdmw_normal_space"
_ORIGINAL = "cdmw_resolution_original"
_ORIGINAL_HASH = "cdmw_resolution_source_hash"
_COPY_HASH = "cdmw_resolution_copy_hash"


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


def _img_key(image: Any) -> int:
    ptr = getattr(image, "as_pointer", None)
    if callable(ptr):
        try:
            raw = int(ptr())
            if raw:
                return raw
        except Exception:  # noqa: BLE001
            pass
    return id(image)


def iter_role_images(obj) -> list[tuple[str, Any, Any]]:
    """Yield unique `(bridge_role, image, material)` entries across all material slots of `obj`."""

    items: list[tuple[str, Any, Any]] = []
    seen_pairs: set[tuple[str, int]] = set()
    for slot in getattr(obj, "material_slots", ()) or ():
        material = getattr(slot, "material", None)
        tree = getattr(material, "node_tree", None) if material is not None else None
        if material is None or not getattr(material, "use_nodes", True) or tree is None:
            continue
        shader = next((n for n in tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if shader is None:
            continue
        slot_albedo = None
        for role, sockets in (
            ("albedo", ("Base Color",)),
            ("roughness_metallic", ("Roughness", "Metallic")),
            ("emissive", ("Emission Color",)),
            ("normal", ("Normal",)),
            ("alpha_cutout", ("Alpha",)),
        ):
            for socket in sockets:
                if socket not in shader.inputs:
                    continue
                image = _linked_image(shader.inputs[socket])
                if image is None:
                    continue
                if role == "albedo":
                    slot_albedo = image
                elif role == "alpha_cutout" and image is slot_albedo:
                    continue
                pair = (role, _img_key(image))
                if pair not in seen_pairs:
                    seen_pairs.add(pair)
                    items.append((role, image, material))
                break
    return items


def role_images(obj) -> dict[str, Any]:
    """{bridge role: image} across one Part's material slots."""

    found: dict[str, Any] = {}
    for role, image, _material in iter_role_images(obj):
        found.setdefault(role, image)
    return found


def mark_sources(objects: Iterable, *, hash_cache: dict[int, str] | None = None) -> None:
    """Record initial pixel hashes, normal space, and baked-preview origin markers."""

    from . import blender_io

    seen = hash_cache if hash_cache is not None else {}
    keep_images: list[Any] = []
    _role_sockets = (
        ("albedo", ("Base Color",)),
        ("roughness_metallic", ("Roughness", "Metallic")),
        ("normal", ("Normal",)),
    )
    for obj in objects:
        entries = iter_role_images(obj)
        if not entries:
            continue
        baked_by_img_role: dict[tuple[int, str], bool] = {}
        for slot in getattr(obj, "material_slots", ()) or ():
            mat = getattr(slot, "material", None)
            prov = blender_io.material_provenance_of(mat)
            if not isinstance(prov, dict):
                continue
            raw_roles = prov.get("baked_preview_roles")
            baked_roles: set[str] = (
                {str(r) for r in raw_roles if str(r)}
                if isinstance(raw_roles, (list, tuple, set)) and raw_roles
                else ({"albedo"} if prov.get("baked_preview") else set())
            )
            if not baked_roles:
                continue
            tree = getattr(mat, "node_tree", None)
            if not getattr(mat, "use_nodes", True) or tree is None:
                continue
            shader = next((n for n in tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
            if shader is None:
                continue
            for role, sockets in _role_sockets:
                if role not in baked_roles:
                    continue
                for s_name in sockets:
                    if s_name in shader.inputs:
                        img = _linked_image(shader.inputs[s_name])
                        if img is not None:
                            keep_images.append(img)
                            baked_by_img_role[(_img_key(img), role)] = True
                            break
        has_flip = blender_io.has_normal_flip(obj) if any(r == "normal" for r, _, _ in entries) else False
        for role, image, _mat in entries:
            keep_images.append(image)
            if role == material_factors.ROLE:
                material_factors.remember(_mat, image)
            image[SPACE_PROP] = (rules.DIRECTX if has_flip else rules.OPENGL) if role == "normal" else rules.DIRECTX
            img_id = _img_key(image)
            digest = seen.get(img_id)
            if digest is None:
                digest = _hash(image)
                seen[img_id] = digest
            image["cdmw_pixels_hash"] = digest
            if baked_by_img_role.get((img_id, role)) and digest:
                image["cdmw_baked_preview"] = True
                image["cdmw_baked_role"] = role
                image["cdmw_baked_hash"] = digest
                if role == "albedo":
                    image["cdmw_baked_albedo_hash"] = digest


def refresh_pixel_hashes(objects: Iterable, sent_hashes: Mapping[int, str], sent_factors=None) -> None:
    """Acknowledge the pixels sent for review, leaving later paint strokes dirty."""
    if not sent_hashes:
        return
    for obj in objects:
        for _role, image, _mat in iter_role_images(obj):
            digest = sent_hashes.get(_img_key(image))
            if digest:
                image["cdmw_pixels_hash"] = digest
            if _role == material_factors.ROLE and sent_factors:
                factors = sent_factors.get(_img_key(_mat))
                if factors is not None:
                    material_factors.acknowledge(_mat, factors)


def has_changed_textures(objects: Iterable, *, hash_cache: dict[int, str] | None = None) -> bool:
    """True when any role image across any material slot differs from its last synced pixel hash."""

    seen = hash_cache if hash_cache is not None else {}
    keep_images: list[Any] = []
    for obj in objects:
        for _role, image, _mat in iter_role_images(obj):
            keep_images.append(image)
            if _role == material_factors.ROLE and material_factors.current(_mat, image) != material_factors.synced(_mat):
                return True
            img_id = _img_key(image)
            current = seen.get(img_id)
            if current is None:
                current = _hash(image)
                seen[img_id] = current
            if current and image.get("cdmw_pixels_hash") != current:
                return True
    return False


def modified_baked_preview_warnings(
    objects: Iterable,
    *,
    fast_dirty_only: bool = False,
    hash_cache: dict[int, str] | None = None,
) -> tuple[list[str], list[tuple[str, int, str]]]:
    """Detect any painted-over baked preview texture across all material slots."""

    warnings: list[str] = []
    modified_keys: list[tuple[str, int, str]] = []
    seen_warnings: set[tuple[str, int, str]] = set()
    seen = hash_cache if hash_cache is not None else {}
    keep_images: list[Any] = []
    for obj in objects:
        aid = str(obj.get("cdmw_asset_id") or "asset")
        pidx = int(obj.get("cdmw_part_index", -1))
        for role, image, _mat in iter_role_images(obj):
            if not image.get("cdmw_baked_preview"):
                continue
            baked_role = str(image.get("cdmw_baked_role") or role)
            if fast_dirty_only:
                changed = bool(getattr(image, "is_dirty", False))
            else:
                keep_images.append(image)
                img_id = _img_key(image)
                current = seen.get(img_id)
                if current is None:
                    current = _hash(image)
                    seen[img_id] = current
                if not current:
                    continue
                orig_hash = image.get("cdmw_baked_hash") or image.get("cdmw_baked_albedo_hash") or image.get("cdmw_pixels_hash")
                changed = bool(orig_hash != current)
            if not changed:
                continue
            key = (aid, pidx, baked_role)
            if key in seen_warnings:
                continue
            seen_warnings.add(key)
            modified_keys.append(key)
            warnings.append(
                f"{obj.name}: painted over a baked layered preview ({baked_role}); importing this flattens the game's layered dyeable shader."
            )
    return warnings, modified_keys


def _hash(image) -> str:
    # A clean working copy represents the original in both role sends and
    # session fingerprints. The first paint stroke must still count as an edit.
    digest = _content_hash(image)
    if digest and digest == image.get(_COPY_HASH):
        return image.get(_ORIGINAL_HASH) or digest
    return digest


def _content_hash(image) -> str:
    import hashlib

    is_dirty = bool(getattr(image, "is_dirty", False))
    if not is_dirty:
        packed = getattr(image, "packed_file", None)
        if packed is not None:
            packed_data = getattr(packed, "data", None)
            if packed_data:
                return "packed:" + hashlib.sha256(packed_data).hexdigest()
        if getattr(image, "source", "") == "FILE":
            raw_path = str(getattr(image, "filepath", "") or "").strip()
            if raw_path:
                bp = getattr(bpy, "path", None)
                abspath_fn = getattr(bp, "abspath", None) if bp is not None else None
                resolved_raw = str(abspath_fn(raw_path)) if callable(abspath_fn) else raw_path
                try:
                    disk_path = Path(resolved_raw)
                    if disk_path.is_file() and disk_path.stat().st_size <= 256 * 1024 * 1024:
                        return "file:" + hashlib.sha256(disk_path.read_bytes()).hexdigest()
                except OSError:
                    pass
    pixels_prop = getattr(image, "pixels", ())
    total = len(pixels_prop)
    if total <= 0:
        return ""
    pixels = np.empty(total, dtype=np.float32)
    pixels_prop.foreach_get(pixels)
    return hashlib.sha256(memoryview(pixels)).hexdigest()


def _limited_image(image, limit: int):
    """Return a packed working copy, the original, or None for an unsafe change."""
    original = image.get(_ORIGINAL, image)
    if (not isinstance(original, bpy.types.Image) or original.source != "FILE" or original.is_multiview
            or image.is_dirty or original.is_dirty or original.library is not None or image.library is not None):
        return None
    if image == original and (not limit or max(image.size) <= limit):
        return image
    # Never discard paint, a changed source on disk, or a later CDMW update.
    digest = _content_hash(original)
    if not digest or original.get("cdmw_pixels_hash", digest) != digest:
        return None
    if image != original and (image.get(_ORIGINAL_HASH) != digest or _content_hash(image) != image.get(_COPY_HASH)):
        return None
    width, height = original.size
    if min(width, height) <= 0:
        return None
    size = rules.limited_size(width, height, limit)
    if size == (width, height):
        return original
    if size == tuple(image.size):
        return image
    result = original.copy()
    try:
        result.name = f"{original.name} ({max(size)} px)"
        result.scale(*size)
        result.filepath_raw = ""  # Saving the working copy cannot overwrite the source.
        result.pack()
        result[_ORIGINAL] = original
        result[_ORIGINAL_HASH] = digest
        result[_COPY_HASH] = _content_hash(result)
    except Exception:
        bpy.data.images.remove(result)
        raise
    return result


def resize_selected_textures(objects: Iterable, limit: int) -> tuple[int, int]:
    """Rebind local image nodes only on selected meshes. Zero restores the import."""
    bindings = []
    images = {}
    for obj in objects:
        if obj.type != "MESH" or not obj.is_editable:
            continue
        for slot in obj.material_slots:
            material = slot.material
            if not material or not material.node_tree or not material.is_editable:
                continue
            nodes = [(n.name, n.image) for n in material.node_tree.nodes if n.type == "TEX_IMAGE" and n.image]
            if nodes:
                bindings.append((obj, slot, material, nodes))
                for _, image in nodes:
                    images[_img_key(image)] = image

    changed = {}
    skipped = 0
    for key, image in images.items():
        try:
            result = _limited_image(image, limit)
        except (RuntimeError, ValueError, OSError):
            result = None
        if result is None:
            skipped += 1
        elif result != image:
            changed[key] = result

    materials = {}
    for obj, slot, material, nodes in bindings:
        if not any(_img_key(image) in changed for _, image in nodes):
            continue
        shared_mesh = slot.link == "DATA" and obj.data.users > 1
        if shared_mesh or material.users > 1 or material in materials:
            if material not in materials:
                materials[material] = material.copy()
            if shared_mesh:
                slot.link = "OBJECT"
            material = materials[material]
            slot.material = material
        for name, image in nodes:
            replacement = changed.get(_img_key(image))
            if replacement is not None:
                material.node_tree.nodes[name].image = replacement

    for key, replacement in changed.items():
        old = images[key]
        if not old.users and old.get(_ORIGINAL) is not None:
            bpy.data.images.remove(old, do_unlink=False)
        original = replacement.get(_ORIGINAL)
        if original and original.users == 1 and (original.packed_file or replacement[_ORIGINAL_HASH].startswith("file:")):
            original.buffers_free()
    return len(changed), skipped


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
    hash_cache: dict[int, str] | None = None,
    sent_hashes: dict[int, str] | None = None,
    sent_factors: dict[int, tuple] | None = None,
) -> list[dict[str, Any]]:
    """PNG refs for every changed role image of the tagged Parts; normals go to DirectX."""

    refs = []
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    exported_slots: set[tuple[str, int, str]] = set()
    seen = hash_cache if hash_cache is not None else {}
    keep_images: list[Any] = []
    for obj in parts:
        aid = str(obj["cdmw_asset_id"])
        pidx = int(obj["cdmw_part_index"])
        for role, image, _mat in iter_role_images(obj):
            if (aid, pidx, role) in exported_slots:
                continue
            keep_images.append(image)
            img_id = _img_key(image)
            current_hash = seen.get(img_id)
            if current_hash is None:
                current_hash = _hash(image)
                seen[img_id] = current_hash
            factors = None
            factor_change = False
            if role == material_factors.ROLE:
                factors = material_factors.current(_mat, image)
                factor_change = factors != material_factors.synced(_mat)
            if not current_hash or (image.get("cdmw_pixels_hash") == current_hash and not factor_change):
                continue  # unchanged since CDMW sent it
            if tuple(image.size) == (0, 0):
                continue
            baked_modified = False
            if image.get("cdmw_baked_preview"):
                orig_baked_hash = image.get("cdmw_baked_hash") or image.get("cdmw_baked_albedo_hash")
                if orig_baked_hash == current_hash and not factor_change:
                    if warnings_out is not None:
                        warnings_out.append(
                            f"{obj.name}: skipped unmodified baked preview ({role}) to preserve native layered shader and dye masks."
                        )
                    continue
                baked_modified = True
                if warnings_out is not None:
                    warnings_out.append(
                        f"{obj.name}: painted over a baked layered preview ({role}); importing this overwrites the game's layered dyeable shader with a flat texture."
                    )
            data, width, height = _rgba8(image, role=role)
            if role == material_factors.ROLE:
                data = material_factors.apply(data, _mat, factors)
                if sent_factors is not None and factors is not None:
                    sent_factors[_img_key(_mat)] = factors
            space = str(image.get(SPACE_PROP, rules.OPENGL))
            data = rules.to_space(data, role, space, rules.DIRECTX)
            target = folder / f"{aid}-{pidx}-{role}.png"
            _write_png(target, data, width, height, is_color=role in {"albedo", "emissive"})
            if sent_hashes is not None:
                sent_hashes[img_id] = current_hash
            exported_slots.add((aid, pidx, role))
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
        entry = next((entry for entry in iter_role_images(obj) if entry[0] == role), None)
        if entry is None:
            continue
        _, image, material = entry
        path = protocol.resolve_payload(session.root, ref)
        incoming = bpy.data.images.load(str(path), check_existing=False)
        try:
            try:
                incoming.colorspace_settings.name = image.colorspace_settings.name
            except (AttributeError, TypeError):
                pass
            width, height = incoming.size
            if role == material_factors.ROLE:
                material_factors.reset_controls(material, image)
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
            for key in (_ORIGINAL, _ORIGINAL_HASH, _COPY_HASH):
                if key in image:
                    del image[key]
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
    "resize_selected_textures",
    "role_images",
]
