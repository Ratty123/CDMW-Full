"""Transfer packed material maps without touching unrelated game channels.

glTF's metallicRoughnessTexture stores two linear scalars in G and B.
Its R and A never author occlusion or transparency on a CDMW return.
"""

from __future__ import annotations

from collections.abc import Mapping


# Source channels in (occlusion, roughness, metallic) order, following the
# packed texture profiles in material_profiles and mesh_dotnet_material_channels.
_GLTF_LAYOUT = "orm"
_CHANNELS = {_GLTF_LAYOUT: (0, 1, 2), "rma": (2, 0, 1), "mra": (2, 1, 0)}
_ALIASES = {
    "arm": "orm", "aorm": "orm", "ao_roughness_metallic_alpha": "orm",
    "metallic_roughness": "orm", "metallicroughness": "orm", "gltf_metallic_roughness": "orm",
    "roughness_metallic_ao_alpha": "rma", "metallic_roughness_ao_alpha": "mra",
}


def _layout(value: str) -> str:
    key = str(value).strip().casefold()
    key = _ALIASES.get(key, key)
    if key not in _CHANNELS:
        raise ValueError(f"Unsupported material packing {value!r}. Expected ORM, ARM, RMA or MRA.")
    return key


def source_material_layout(part: object) -> str:
    """Keep the editor's explicitly identified packing. Never guess from a suffix."""
    subtype, channels = "", ()
    if any(getattr(part, field, None) for field in (
        "preview_material_texture_inputs", "preview_material_texture_subtype",
        "preview_material_texture_packed_channels",
    )):
        from cdmw.services.mesh_dotnet_material_channels import _material_texture_metadata

        subtype, channels = _material_texture_metadata(part)
    if subtype in _CHANNELS or subtype in _ALIASES:
        return _layout(subtype)
    if subtype == "specular":
        # CDMW labels the game's _sp maps this way, even with ("specular",)
        # as their only channel. The shader decides if G/B are both writable.
        return ""
    if subtype in {
        "material_mask", "material_response", "mask", "specular_glossiness",
        "specularglossiness", "gltf_specular_glossiness",
    }:
        return "unsupported"
    if channels:
        labels = tuple(c.replace("metalness", "metallic").replace("occlusion", "ao") for c in channels)
        if labels == ("roughness", "metallic"):
            return _GLTF_LAYOUT
        for key, order in _CHANNELS.items():
            if len(labels) >= 3 and tuple(labels[i] for i in order) == ("ao", "roughness", "metallic"):
                return key
        return "unsupported"
    # An authored glTF binding is itself a declaration of G/B packing. Game
    # previews may also use this slot but must pass the shader checks below.
    authored = getattr(part, "interchange_material", None)
    if not subtype and isinstance(authored, Mapping):
        textures = authored.get("textures") or {}
        extras = authored.get("extras") or {}
        if "metallicRoughnessTexture" in textures and "cdmw_game_material" not in extras:
            return _GLTF_LAYOUT
    return ""


def material_layout(part: Mapping) -> str:
    """Resolve a sent Part against explicit packing or a verified game shader."""
    from cdmw.core.pac_xml_surface_layer import MATERIAL_TEXTURE_SURFACE_SHADERS, SURFACE_LAYER_SHADERS

    provenance = part.get("material_provenance") or {}
    if len(part.get("material_provenance_by_name") or {}) > 1:
        raise ValueError("This part has multiple materials. Pick a single material before syncing its surface.")
    if "roughness_metallic" in (provenance.get("baked_preview_roles") or ()):
        raise ValueError("This surface is a baked preview. Edit its individual material layers in CDMW.")
    shader = str(provenance.get("shader", "") or "").strip()
    if shader.casefold() in {s.casefold() for s in SURFACE_LAYER_SHADERS}:
        raise ValueError(f"{shader} uses detail layers. Edit their material masks in CDMW.")
    direct = shader.casefold() in {s.casefold() for s in MATERIAL_TEXTURE_SURFACE_SHADERS}
    if shader and not direct:
        raise ValueError(f"{shader} has no verified metallic-roughness material map.")
    layout = part.get("material_layout") or provenance.get("material_layout")
    if layout:
        return _layout(layout)
    if direct:
        return _GLTF_LAYOUT
    raise ValueError("This part has no verified metallic-roughness channel layout.")


def _pixels(value):
    import numpy as np

    pixels = np.asarray(value)
    if pixels.dtype != np.uint8 or pixels.ndim != 3 or pixels.shape[2] != 4 or not pixels.size:
        raise ValueError("Material textures need nonempty RGBA8 pixels.")
    return pixels


def material_to_gltf(rgba, layout: str):
    """Pack the original material as linear RGBA8 with G roughness and B metal."""
    channels = _CHANNELS[_layout(layout)]
    return _pixels(rgba).take((*channels, 3), axis=2)


def material_from_gltf(gltf_rgba, current_rgba, layout: str):
    """Merge G/B onto the current game texture, retaining its size, AO and alpha."""
    _, roughness, metallic = _CHANNELS[_layout(layout)]
    incoming = _pixels(gltf_rgba)
    result = _pixels(current_rgba).copy()
    height, width = result.shape[:2]
    for source, target in ((1, roughness), (2, metallic)):
        plane = incoming[..., source]
        if plane.shape != (height, width):
            from PIL import Image

            # Resample scalar planes separately. RGBA resampling premultiplies
            # by alpha and loses data wherever the unrelated alpha is zero.
            plane = Image.fromarray(plane).resize((width, height), Image.Resampling.BILINEAR)
        result[..., target] = plane
    return result


def repack_material_images(document: dict, binary: bytes, parts: list[dict]) -> bytes:
    """Make the initial bridge GLB use the same G/B order as live updates.

    The editable exporter embeds the original pixels. Leave its private
    companion and all other glTF users of the source image untouched.
    """
    if not any(row.get("material_layout") in ("rma", "mra") for row in parts):
        return binary
    import io

    from PIL import Image

    layouts = {}
    for mesh, part in zip(document["meshes"], parts, strict=True):
        for primitive in mesh.get("primitives", ()):
            index = primitive.get("material")
            if index is None:
                continue
            layout = part.get("material_layout", "orm")
            if layouts.setdefault(index, layout) != layout:
                raise ValueError("Parts sharing one Blender material disagree on the packed texture layout.")
    converted = {}
    append = bytearray()
    for index, layout in layouts.items():
        if layout not in ("rma", "mra"):
            continue
        mat = document["materials"][index]
        provenance = mat.get("extras", {}).get("cdmw_game_material", {})
        if "roughness_metallic" in (provenance.get("baked_preview_roles") or ()):
            continue  # The preview baker already outputs ORM.
        slot = mat.get("pbrMetallicRoughness", {}).get("metallicRoughnessTexture")
        if slot is None:
            continue
        texture = document["textures"][slot["index"]]
        key = (texture["source"], layout)
        if key not in converted:
            image = document["images"][texture["source"]]
            view = document["bufferViews"][image["bufferView"]]
            offset = view.get("byteOffset", 0)
            data = binary[offset:offset + view["byteLength"]]
            with Image.open(io.BytesIO(data)) as original:
                pixels = material_to_gltf(original.convert("RGBA"), layout)
            encoded = io.BytesIO()
            Image.fromarray(pixels).save(encoded, "PNG", compress_level=1)
            raw = encoded.getvalue()
            append.extend(b"\0" * (-len(append) % 4))
            document["bufferViews"].append({
                "buffer": 0, "byteOffset": len(binary) + len(append), "byteLength": len(raw),
            })
            append.extend(raw)
            converted[key] = len(document["images"])
            document["images"].append({
                "name": f"{image.get('name', 'Material')}_orm", "mimeType": "image/png",
                "bufferView": len(document["bufferViews"]) - 1,
            })
        slot["index"] = len(document["textures"])
        document["textures"].append({**texture, "source": converted[key]})
    if not append:
        return binary
    document["buffers"][0]["byteLength"] = len(binary) + len(append)
    return binary + append
