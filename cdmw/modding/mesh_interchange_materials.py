"""Authored material handoff and portable texture companions for mesh exchange."""

from __future__ import annotations

import copy
import hashlib
import io
import math
import json
from collections.abc import Mapping
from pathlib import Path

from cdmw.blender_addon.cdmw_blender_bridge.core.textures import limited_size
from cdmw.core.atomic_file import atomic_write_bytes


_SLOT_KEYS = {
    "base": "baseColorTexture", "diffuse": "baseColorTexture", "basecolor": "baseColorTexture",
    "albedo": "baseColorTexture", "metalness": "metallicTexture",
    "normal": "normalTexture", "material": "metallicRoughnessTexture",
    "metallicroughness": "metallicRoughnessTexture", "orm": "metallicRoughnessTexture",
    "occlusion": "occlusionTexture", "ao": "occlusionTexture",
    "emission": "emissiveTexture", "emissive": "emissiveTexture",
    "roughness": "roughnessTexture", "metallic": "metallicTexture",
    "specular": "specularTexture", "opacity": "opacityTexture", "alpha": "opacityTexture",
    "transparency": "opacityTexture",
}
_COLOR_SLOTS = frozenset({"baseColorTexture", "emissiveTexture"})
_DdsRequest = tuple[str, bool, int]


def _number(value, default):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return result if math.isfinite(result) else default


def _is_two_channel_dds(path: Path) -> bool:
    """BC5 (ATI2) or R8G8, legacy or DX10 header, including the typeless DXGI code."""
    try:
        with path.open("rb") as stream:
            header = stream.read(148)
    except OSError:
        return False
    if len(header) < 128 or header[:4] != b"DDS ":
        return False
    four_cc = header[84:88]
    if four_cc in {b"ATI2", b"BC5U", b"BC5S"}:
        return True
    return four_cc == b"DX10" and len(header) >= 132 and int.from_bytes(header[128:132], "little") in {49, 51, 82, 83, 84}


def _with_reconstructed_normal_z(image):
    """BC5 stores only X and Y; Pillow decodes Z as 0, which reads as a flat-out normal."""
    import numpy as np
    from PIL import Image
    pixels = np.asarray(image, dtype=np.uint8).copy()
    # Bound temporary float arrays even when an 8K normal map is requested.
    for start in range(0, image.height, 128):
        rows = pixels[start:start + 128]
        xy = rows[:, :, :2] / 127.5 - 1.0
        z = np.sqrt(np.maximum(0.0, 1.0 - np.square(xy).sum(axis=2)))
        rows[:, :, 2] = np.clip(np.rint((z + 1.0) * 127.5), 0, 255)
    pixels[:, :, 3] = 255
    return Image.fromarray(pixels)


def _flip_green_rgba(image):
    """Invert the green channel (DirectX -Y <-> OpenGL +Y tangent normal)."""
    import numpy as np
    from PIL import Image
    pixels = np.asarray(image.convert("RGBA"), dtype=np.uint8).copy()
    pixels[:, :, 1] = 255 - pixels[:, :, 1]
    return Image.fromarray(pixels, "RGBA")


def _decode_non_png_to_rgba(source: Path, raw: bytes, *, is_normal: bool, max_dimension: int = 0):
    from tempfile import TemporaryDirectory
    from PIL import Image

    if source.suffix.lower() == ".dds" and source.is_file():
        try:
            from cdmw.core.texture_native import decode_dds_preview_with_directxtex
            with TemporaryDirectory(prefix="cdmw-interchange-dds-") as tmp_dir:
                png = Path(tmp_dir) / "decoded.png"
                decoded_report = decode_dds_preview_with_directxtex(
                    source,
                    png,
                    max_dimension=max_dimension,
                    slot_kind="normal" if is_normal else "base",
                    normal_space="green_up" if is_normal else "directx",
                )
                if decoded_report and png.is_file():
                    with Image.open(png) as img:
                        img.load()
                        decoded = img.convert("RGBA")
                    if is_normal and _is_two_channel_dds(source):
                        decoded = _with_reconstructed_normal_z(decoded)
                    return decoded
        except Exception:  # noqa: BLE001 - fall back to Pillow for synthetic test fixtures
            pass
    with Image.open(io.BytesIO(raw)) as image:
        decoded = image.convert("RGBA")
    if is_normal:
        if _is_two_channel_dds(source):
            decoded = _with_reconstructed_normal_z(decoded)
        if source.suffix.lower() == ".dds":
            decoded = _flip_green_rgba(decoded)
    return decoded


_ALPHA_MODE_MAP = {
    "opaque": "OPAQUE",
    "mask": "MASK",
    "cutout": "MASK",
    "alpha_cutout": "MASK",
    "alphacutout": "MASK",
    "alpha_test": "MASK",
    "alphatest": "MASK",
    "blend": "BLEND",
    "alpha_blend": "BLEND",
    "alphablend": "BLEND",
    "translucent": "BLEND",
}


_PREVIEW_CORE_SLOT_KEYS = {
    "base": "baseColorTexture",
    "albedo": "baseColorTexture",
    "diffuse": "baseColorTexture",
    "basecolor": "baseColorTexture",
    "base_color": "baseColorTexture",
    "normal": "normalTexture",
    "material": "metallicRoughnessTexture",
    "roughness_metallic": "metallicRoughnessTexture",
    "metallicroughness": "metallicRoughnessTexture",
    "metallic_roughness": "metallicRoughnessTexture",
    "emissive": "emissiveTexture",
    "emission": "emissiveTexture",
    "opacity": "opacityTexture",
    "alpha": "opacityTexture",
    "ao": "occlusionTexture",
    "occlusion": "occlusionTexture",
}


_BAKED_ROLE_MAP = {
    "baseColorTexture": "albedo",
    "metallicRoughnessTexture": "roughness_metallic",
    "normalTexture": "normal",
}


def _existing_preview_core_path(raw: object, package_dir: Path | None) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        candidate = Path(text)
        if candidate.is_absolute():
            return str(candidate) if candidate.is_file() else ""
        if package_dir is not None:
            resolved = package_dir / candidate
            return str(resolved) if resolved.is_file() else ""
    except OSError:
        return ""
    return ""


def _is_mask_material_ref(path_hint: object, packed_channels: object = "") -> bool:
    if str(packed_channels or "").strip():
        return False
    hint = str(path_hint or "").replace("\\", "/").strip()
    if not hint:
        return False
    stem = Path(hint).stem.casefold()
    if stem.endswith(("_ma", "_mg", "_mask")):
        return True
    return "_mask" in stem and "roughness" not in stem and "metal" not in stem


def _valid_nonwhite_rgb(values: object) -> tuple[float, float, float] | None:
    if not isinstance(values, (list, tuple)) or len(values) < 3:
        return None
    rgb = (_number(values[0], 1.0), _number(values[1], 1.0), _number(values[2], 1.0))
    if all(0.0 <= c <= 1.0 for c in rgb) and any(c > 0.0 for c in rgb) and any(abs(c - 1.0) > 1e-4 for c in rgb):
        return rgb
    return None


def preview_core_material_properties(submesh) -> dict[str, object]:
    """Extract scalar/emissive presentation extras from a bound Preview Core material source."""

    overrides = getattr(submesh, "preview_native_material_overrides", None)
    if not isinstance(overrides, Mapping):
        return {}
    source = overrides.get("preview_core_material_source")
    if not isinstance(source, Mapping):
        return {}
    batch = source.get("batch")
    if not isinstance(batch, Mapping):
        return {}
    from cdmw.modding.material_layer_bake import _extract_presentation_extras

    return _extract_presentation_extras(batch)


def preview_core_normal_path(submesh) -> str:
    """Return a bound Preview Core normal texture path without triggering baking."""

    overrides = getattr(submesh, "preview_native_material_overrides", None)
    if not isinstance(overrides, Mapping):
        return ""
    source = overrides.get("preview_core_material_source")
    if not isinstance(source, Mapping):
        return ""
    batch = source.get("batch")
    if not isinstance(batch, Mapping):
        return ""
    pkg_text = str(source.get("package") or "").strip()
    package_dir: Path | None = None
    if pkg_text:
        pkg_path = Path(pkg_text)
        package_dir = pkg_path.parent if (pkg_path.is_file() or pkg_path.suffix.lower() == ".json") else pkg_path

    raw_textures = batch.get("textures")
    if isinstance(raw_textures, Mapping):
        raw_ref = raw_textures.get("normal")
        ref_path = raw_ref.get("path") if isinstance(raw_ref, Mapping) else raw_ref
        resolved = _existing_preview_core_path(ref_path, package_dir)
        if resolved:
            return resolved

    dds_textures = batch.get("dds_textures")
    if isinstance(dds_textures, Mapping):
        desc = dds_textures.get("normal")
        ref_path = (desc.get("source_path") or desc.get("path")) if isinstance(desc, Mapping) else desc
        resolved = _existing_preview_core_path(ref_path, package_dir)
        if resolved:
            return resolved

    layers = batch.get("material_layers")
    if isinstance(layers, (list, tuple)):
        for layer in layers:
            if isinstance(layer, Mapping):
                resolved = _existing_preview_core_path(layer.get("normal_source"), package_dir)
                if resolved:
                    return resolved
    return ""


def preview_core_material_texture_slots(
    submesh,
) -> tuple[dict[str, dict[str, object]], tuple[float, float, float] | None]:
    """Resolve existing texture file slots from a bound Preview Core material source."""

    slots, fallback_tint, _baked, _meta = _preview_core_material_texture_slots_with_meta(submesh)
    return slots, fallback_tint


def submesh_has_disk_texture(submesh) -> bool:
    """Return True when `submesh` already references an existing disk texture without triggering bakes."""

    source = getattr(submesh, "interchange_material", None)
    if isinstance(source, Mapping):
        for info in (source.get("textures") or {}).values():
            raw = str((info or {}).get("path", "") or "").strip() if isinstance(info, Mapping) else ""
            if raw and Path(raw).is_file():
                return True

    for row in getattr(submesh, "texture_slots", ()) or ():
        if isinstance(row, (tuple, list)) and len(row) >= 2:
            raw = str(row[1] or "").strip()
            if raw and Path(raw).is_file():
                return True

    for row in getattr(submesh, "preview_material_texture_inputs", ()) or ():
        if str(getattr(row, "sidecar_kind", "") or getattr(row, "sidecar_path", "") or ""):
            continue
        raw = str(
            getattr(row, "source_texture_path", "")
            or getattr(row, "source_dds_path", "")
            or getattr(row, "preview_texture_path", "")
            or ""
        ).strip()
        if raw and Path(raw).is_file():
            return True

    for attr in (
        "preview_texture_path",
        "preview_normal_texture_path",
        "preview_material_texture_path",
        "preview_emissive_texture_path",
        "texture",
    ):
        raw = str(getattr(submesh, attr, "") or "").strip()
        if raw and Path(raw).is_file():
            return True

    overrides = getattr(submesh, "preview_native_material_overrides", None)
    pc_source = overrides.get("preview_core_material_source") if isinstance(overrides, Mapping) else None
    batch = pc_source.get("batch") if isinstance(pc_source, Mapping) else None
    if isinstance(batch, Mapping):
        pkg_text = str(pc_source.get("package") or "").strip()
        package_dir: Path | None = None
        if pkg_text:
            pkg_path = Path(pkg_text)
            package_dir = pkg_path.parent if (pkg_path.is_file() or pkg_path.suffix.lower() == ".json") else pkg_path
        for group_key in ("textures", "dds_textures"):
            mapping = batch.get(group_key)
            if isinstance(mapping, Mapping):
                for ref in mapping.values():
                    raw_ref = (ref.get("source_path") or ref.get("path")) if isinstance(ref, Mapping) else ref
                    if _existing_preview_core_path(raw_ref, package_dir):
                        return True
        layers = batch.get("material_layers")
        if isinstance(layers, (list, tuple)):
            for layer in layers:
                if not isinstance(layer, Mapping):
                    continue
                for key in ("diffuse_source", "normal_source", "material_source", "mask_source"):
                    if _existing_preview_core_path(layer.get(key), package_dir):
                        return True
    return False


def _preview_core_material_texture_slots_with_meta(
    submesh,
    *,
    bake_max_size: int | None = None,
    prebaked: Mapping[str, object] | None = None,
) -> tuple[dict[str, dict[str, object]], tuple[float, float, float] | None, frozenset[str], dict[str, object]]:
    """Resolve existing texture file slots plus baked keys and batch surface metadata."""

    overrides = getattr(submesh, "preview_native_material_overrides", None)
    if not isinstance(overrides, Mapping):
        return {}, None, frozenset(), {}
    source = overrides.get("preview_core_material_source")
    if not isinstance(source, Mapping):
        return {}, None, frozenset(), {}
    batch = source.get("batch")
    if not isinstance(batch, Mapping):
        return {}, None, frozenset(), {}
    pkg_text = str(source.get("package") or "").strip()
    package_dir: Path | None = None
    if pkg_text:
        pkg_path = Path(pkg_text)
        package_dir = pkg_path.parent if (pkg_path.is_file() or pkg_path.suffix.lower() == ".json") else pkg_path

    slots: dict[str, dict[str, object]] = {}
    baked_keys: set[str] = set()
    cull_back_faces = source.get("cull_back_faces")
    explicit_double_sided = bool(batch.get("two_sided", batch.get("double_sided", False)))
    batch_meta: dict[str, object] = {
        "alpha_mode": str(batch.get("alpha_mode", "") or "").strip(),
        "alpha_cutoff": batch.get("alpha_threshold", batch.get("alpha_cutoff")),
        "double_sided": explicit_double_sided or (cull_back_faces is not True),
        "base_tint_only_fallback": bool(batch.get("base_tint_only_fallback", False)),
    }

    if isinstance(batch.get("material_layers"), (list, tuple)) and batch.get("material_layers"):
        from cdmw.modding.material_layer_bake import bake_preview_core_material

        if prebaked is not None:
            baked = dict(prebaked)
        elif bake_max_size is None:
            baked = bake_preview_core_material(source)
        else:
            try:
                baked = bake_preview_core_material(source, max_size=int(bake_max_size))
            except TypeError:
                baked = bake_preview_core_material(source)
        baked_base = str(baked.get("base_path") or "").strip()
        if baked_base and Path(baked_base).is_file():
            slots["baseColorTexture"] = {"path": baked_base, "texCoord": 0}
            baked_keys.add("baseColorTexture")
        baked_orm = str(baked.get("metallic_roughness_path") or "").strip()
        if baked_orm and Path(baked_orm).is_file():
            slots["metallicRoughnessTexture"] = {"path": baked_orm, "texCoord": 0}
            baked_keys.add("metallicRoughnessTexture")
        baked_normal = str(baked.get("normal_path") or "").strip()
        if baked_normal and Path(baked_normal).is_file():
            slots["normalTexture"] = {"path": baked_normal, "texCoord": 0, "normal_space": "opengl"}
            baked_keys.add("normalTexture")

    raw_textures = batch.get("textures")
    if isinstance(raw_textures, Mapping):
        for raw_slot, raw_ref in raw_textures.items():
            key = _PREVIEW_CORE_SLOT_KEYS.get(str(raw_slot or "").strip().casefold())
            if not key or key in slots:
                continue
            ref_path = raw_ref.get("path") if isinstance(raw_ref, Mapping) else raw_ref
            resolved = _existing_preview_core_path(ref_path, package_dir)
            if not resolved:
                continue
            if key == "metallicRoughnessTexture" and _is_mask_material_ref(resolved):
                continue
            slots[key] = {"path": resolved, "texCoord": 0}

    dds_textures = batch.get("dds_textures")
    if isinstance(dds_textures, Mapping):
        for raw_slot, descriptor in dds_textures.items():
            key = _PREVIEW_CORE_SLOT_KEYS.get(str(raw_slot or "").strip().casefold())
            if not key or key in slots:
                continue
            if isinstance(descriptor, Mapping):
                ref_path = descriptor.get("source_path") or descriptor.get("path")
                hint = descriptor.get("archive_path") or descriptor.get("declared_texture_path") or ref_path
                packed = descriptor.get("packed_channels", "")
            else:
                ref_path = descriptor
                hint = descriptor
                packed = ""
            resolved = _existing_preview_core_path(ref_path, package_dir)
            if not resolved:
                continue
            if key == "metallicRoughnessTexture" and _is_mask_material_ref(hint or resolved, packed):
                continue
            slots[key] = {"path": resolved, "texCoord": 0}

    fallback_tint: tuple[float, float, float] | None = None
    layers = batch.get("material_layers")
    if isinstance(layers, (list, tuple)) and layers:
        role_rank = {"base": 0, "color_seed": 1, "detail": 2, "grime": 3}
        ordered_layers = sorted(
            (layer for layer in layers if isinstance(layer, Mapping)),
            key=lambda layer: role_rank.get(str(layer.get("layer_role") or "").strip().casefold(), 4),
        )
        for layer in ordered_layers:
            role = str(layer.get("layer_role") or "").strip().casefold()
            if "baseColorTexture" not in slots:
                diff = _existing_preview_core_path(layer.get("diffuse_source"), package_dir)
                if diff:
                    slots["baseColorTexture"] = {"path": diff, "texCoord": 0}
                    if role != "base":
                        fallback_tint = _valid_nonwhite_rgb(layer.get("tint")) or _valid_nonwhite_rgb(
                            batch.get("visible_layer_tint_color")
                        )
            if "normalTexture" not in slots:
                norm = _existing_preview_core_path(layer.get("normal_source"), package_dir)
                if norm:
                    slots["normalTexture"] = {"path": norm, "texCoord": 0}
            if "metallicRoughnessTexture" not in slots:
                mat_hint = layer.get("material_archive_path") or layer.get("material_source")
                mat = _existing_preview_core_path(layer.get("material_source"), package_dir)
                if mat and not _is_mask_material_ref(mat_hint):
                    slots["metallicRoughnessTexture"] = {"path": mat, "texCoord": 0}
            if {"baseColorTexture", "normalTexture", "metallicRoughnessTexture"} <= slots.keys():
                break

    return slots, fallback_tint, frozenset(baked_keys), batch_meta


def interchange_material(
    submesh,
    *,
    bake_max_size: int | None = None,
    prebaked: Mapping[str, object] | None = None,
) -> dict:
    """Use the authored source definition when present, otherwise resolved inputs."""
    provenance = getattr(submesh, "_cdmw_game_material_provenance", None)
    source = getattr(submesh, "interchange_material", None)
    if source:
        copied = copy.deepcopy(source)
        if isinstance(provenance, Mapping) and provenance:
            extras = copied.setdefault("extras", {})
            if isinstance(extras, dict) and "cdmw_game_material" not in extras:
                extras["cdmw_game_material"] = copy.deepcopy(dict(provenance))
        return copied
    parameters = {
        str(getattr(row, "parameter_name", "")).lstrip("_").casefold(): row
        for row in getattr(submesh, "preview_material_parameters", ()) or ()
    }

    def scalar(names, default):
        for name in names:
            row = parameters.get(name.casefold())
            if row is not None:
                return _number(getattr(row, "numeric_value", None) if getattr(row, "numeric_value", None) is not None
                               else getattr(row, "value", None), default)
        return default

    def color(names, default):
        for name in names:
            row = parameters.get(name.casefold())
            values = getattr(row, "color_value", ()) if row is not None else ()
            if len(values or ()) >= 3:
                return [_number(v, 1.0) for v in values[:3]]
        return list(default)

    source_color = getattr(submesh, "preview_color", ()) or ()
    rgba = color(("baseColorFactor", "diffuseFactor"), source_color[:3] if len(source_color) >= 3 else (0.8, 0.8, 0.8))
    rgba.append(scalar(("gltfBaseColorAlphaFactor", "gltfDiffuseAlphaFactor", "opacity", "alpha"), 1.0))
    raw_alpha = str(getattr(submesh, "preview_alpha_mode", "OPAQUE") or "OPAQUE").strip().lower()
    alpha_mode = _ALPHA_MODE_MAP.get(raw_alpha, "OPAQUE")
    result = {
        "pbrMetallicRoughness": {"baseColorFactor": rgba,
                                 "metallicFactor": scalar(("metallicFactor", "metallic", "metalness"), 0.0),
                                 "roughnessFactor": scalar(("roughnessFactor", "roughness"), 0.5)},
        "emissiveFactor": color(("emissiveColor", "emissionColor", "emissiveFactor"), (0.0, 0.0, 0.0)),
        "alphaMode": alpha_mode,
        "doubleSided": bool(getattr(submesh, "preview_double_sided", False)),
        "textures": {},
    }
    if alpha_mode == "MASK":
        cutoff = scalar(("alphaCutoff", "gltfAlphaCutoff", "alphaThreshold"), None)
        if cutoff is None:
            overrides = getattr(submesh, "preview_native_material_overrides", None) or {}
            if isinstance(overrides, dict):
                raw_cutoff = overrides.get("alpha_cutoff", overrides.get("alpha_threshold"))
                if raw_cutoff is not None:
                    cutoff = _number(raw_cutoff, None)
        if cutoff is not None:
            result["alphaCutoff"] = max(0.0, min(1.0, float(cutoff)))
    strength = scalar(("emissiveStrength", "emissionStrength", "gltfEmissiveStrength"), 1.0)
    if strength != 1.0:
        result["extensions"] = {"KHR_materials_emissive_strength": {"emissiveStrength": strength}}
    slots = result["textures"]
    for row in getattr(submesh, "texture_slots", ()) or ():
        if isinstance(row, (tuple, list)) and len(row) >= 2:
            kind, path = str(row[0]), str(row[1])
            normalized_kind = kind.replace("_", "").casefold()
            key = _SLOT_KEYS.get(normalized_kind)
            if key and path:
                entry = {"path": path, "texCoord": 0}
                if key == "opacityTexture" and normalized_kind == "transparency":
                    entry["invert"] = True
                slots.setdefault(key, entry)
    has_game_sidecar_inputs = False
    for row in getattr(submesh, "preview_material_texture_inputs", ()) or ():
        if str(getattr(row, "sidecar_kind", "") or getattr(row, "sidecar_path", "") or ""):
            # Game sidecar inputs (detail normals, masks, layers) are carried by the
            # resolved preview maps below and the companion's protected channels.
            has_game_sidecar_inputs = True
            continue
        kind = str(getattr(row, "semantic_subtype", "") or getattr(row, "semantic_type", "") or "")
        parameter = str(getattr(row, "parameter_name", ""))
        key = _SLOT_KEYS.get(kind.replace("_", "").casefold())
        if key is None and not kind:
            # Only an unclassified input falls back to its name: a clearcoat or
            # sheen roughness map is not the surface roughness.
            token = parameter.casefold()
            key = next((value for kind, value in _SLOT_KEYS.items() if kind in token), None)
        path = str(getattr(row, "source_texture_path", "") or getattr(row, "source_dds_path", "")
                   or getattr(row, "preview_texture_path", "") or "")
        texcoord = next((flag.partition(":")[2] for flag in getattr(row, "blend_flags", ()) or ()
                         if str(flag).startswith("texcoord:")), "0")
        if key and path and key not in slots:
            entry = {"path": path, "texCoord": int(texcoord) if texcoord.isdigit() else 0}
            if key == "opacityTexture" and kind.replace("_", "").casefold() == "transparency":
                entry["invert"] = True
            slots[key] = entry
    # The preview's one material map is the strongest of an imported model's
    # separate roughness or metallic maps, not glTF's packed map: when those were
    # found above, _pack_standard_textures builds the packed map from them. A game
    # material's packed map has no such separate inputs and is kept.
    for key, attr in (("baseColorTexture", "preview_texture_path"), ("normalTexture", "preview_normal_texture_path"),
                      ("metallicRoughnessTexture", "preview_material_texture_path")):
        value = str(getattr(submesh, attr, "") or "")
        if key == "metallicRoughnessTexture" and {"roughnessTexture", "metallicTexture"} & slots.keys():
            continue
        if value and key not in slots:
            slots[key] = {"path": value, "texCoord": 0}
    emission_path = str(getattr(submesh, "preview_emissive_texture_path", "") or "")
    if emission_path and "emissiveTexture" not in slots:
        slots["emissiveTexture"] = {"path": emission_path, "texCoord": 0}
    had_base_before_pc = "baseColorTexture" in slots
    pc_slots, fallback_tint, baked_keys, batch_meta = _preview_core_material_texture_slots_with_meta(
        submesh,
        bake_max_size=bake_max_size,
        prebaked=prebaked,
    )
    for key, info in pc_slots.items():
        if key == "metallicRoughnessTexture" and {"roughnessTexture", "metallicTexture"} & slots.keys():
            continue
        if key in baked_keys:
            slots[key] = dict(info)
        else:
            slots.setdefault(key, dict(info))
    if batch_meta:
        if result["alphaMode"] == "OPAQUE" and batch_meta.get("alpha_mode"):
            mapped_alpha = _ALPHA_MODE_MAP.get(str(batch_meta["alpha_mode"]).strip().lower())
            if mapped_alpha:
                result["alphaMode"] = mapped_alpha
        if result["alphaMode"] == "MASK" and "alphaCutoff" not in result and batch_meta.get("alpha_cutoff") is not None:
            cutoff_val = _number(batch_meta["alpha_cutoff"], None)
            if cutoff_val is not None:
                result["alphaCutoff"] = max(0.0, min(1.0, float(cutoff_val)))
        if not result["doubleSided"] and batch_meta.get("double_sided"):
            result["doubleSided"] = True
    baked_base_used = "baseColorTexture" in baked_keys
    base_from_fallback_layer = (not had_base_before_pc) and ("baseColorTexture" in slots) and (fallback_tint is not None)
    if "baseColorTexture" not in slots and getattr(submesh, "texture", ""):
        slots["baseColorTexture"] = {"path": str(submesh.texture), "texCoord": 0}
    if "normalTexture" in slots and "scale" not in slots["normalTexture"]:
        normal_path_lower = str(slots["normalTexture"].get("path", "") or "").lower()
        strength = float(getattr(submesh, "preview_normal_texture_strength", 0.0) or 0.0)
        fallback_scale = 1.0 if (has_game_sidecar_inputs or normal_path_lower.endswith(".dds") or not strength) else strength
        slots["normalTexture"]["scale"] = scalar(
            ("normalScale", "normalStrength", "gltfNormalScale", "gltfTextureScale_normal", "gltfTextureScale"),
            fallback_scale,
        )
    # glTF multiplies each texture by its scalar factor. Avoid default 0.8/0.5/0.0
    # preview fallbacks wiping out textured metalness, emission, roughness, or albedo.
    pc_props = preview_core_material_properties(submesh) if pc_slots else {}
    pbr = result["pbrMetallicRoughness"]
    if ("metallicTexture" in slots or "metallicRoughnessTexture" in slots) and not any(
        name.casefold() in parameters for name in ("metallicFactor", "metallic", "metalness")
    ):
        pbr["metallicFactor"] = 1.0
    elif "metallic_factor" in pc_props and not any(
        name.casefold() in parameters for name in ("metallicFactor", "metallic", "metalness")
    ):
        pbr["metallicFactor"] = float(pc_props["metallic_factor"])
    if ("roughnessTexture" in slots or "metallicRoughnessTexture" in slots) and not any(
        name.casefold() in parameters for name in ("roughnessFactor", "roughness")
    ):
        pbr["roughnessFactor"] = 1.0
    elif "roughness_factor" in pc_props and not any(
        name.casefold() in parameters for name in ("roughnessFactor", "roughness")
    ):
        pbr["roughnessFactor"] = float(pc_props["roughness_factor"])
    if "baseColorTexture" in slots and not any(
        name.casefold() in parameters for name in ("baseColorFactor", "diffuseFactor")
    ):
        if baked_base_used:
            pbr["baseColorFactor"] = [1.0, 1.0, 1.0, pbr["baseColorFactor"][3]]
        elif base_from_fallback_layer and fallback_tint is not None:
            pbr["baseColorFactor"] = [*fallback_tint, pbr["baseColorFactor"][3]]
        elif "baseColorTexture" in pc_slots and not batch_meta.get("base_tint_only_fallback"):
            pbr["baseColorFactor"] = [1.0, 1.0, 1.0, pbr["baseColorFactor"][3]]
        elif len(source_color) < 3:
            pbr["baseColorFactor"] = [1.0, 1.0, 1.0, pbr["baseColorFactor"][3]]
    if "emissiveTexture" in slots and not any(
        name.casefold() in parameters for name in ("emissiveColor", "emissionColor", "emissiveFactor")
    ):
        emi_rgb = pc_props.get("emissive_factor")
        result["emissiveFactor"] = list(emi_rgb) if isinstance(emi_rgb, (list, tuple)) and len(emi_rgb) == 3 else [1.0, 1.0, 1.0]
        emi_str = pc_props.get("emissive_strength")
        if isinstance(emi_str, (int, float)) and float(emi_str) > 1.0 and not any(
            name.casefold() in parameters for name in ("emissiveStrength", "emissionStrength", "gltfEmissiveStrength")
        ):
            result["extensions"] = {"KHR_materials_emissive_strength": {"emissiveStrength": float(emi_str)}}
    if isinstance(provenance, Mapping) and provenance:
        cdmw_prov = copy.deepcopy(dict(provenance))
        if batch_meta:
            cdmw_prov["baked_preview"] = bool(baked_base_used)
            baked_roles = sorted(
                _BAKED_ROLE_MAP[k]
                for k in baked_keys
                if k in _BAKED_ROLE_MAP
            )
            if baked_roles:
                cdmw_prov["baked_preview_roles"] = baked_roles
            else:
                cdmw_prov.pop("baked_preview_roles", None)
        else:
            cdmw_prov["baked_preview"] = bool(provenance.get("baked_preview", False))
        result.setdefault("extras", {})["cdmw_game_material"] = cdmw_prov
    return result


def _dds_decode_limit(source: Path, slot: str, limit: int) -> int:
    # DirectXTex's preview resize premultiplies RGB by alpha. Only color or
    # two-channel normals can use it. Filter packed data per channel below.
    if limit and (slot in _COLOR_SLOTS or (slot == "normalTexture" and _is_two_channel_dds(source))):
        return limit
    return 0


def predecode_interchange_dds_textures(
    submeshes,
    output_dir: Path,
    source_dir: Path | None = None,
    *,
    resolved_materials: list[dict] | tuple[dict, ...] | None = None,
    max_dimension: int = 0,
) -> dict[_DdsRequest, Path]:
    """Decode all unique referenced `.dds` textures in one DirectXTex batch call."""

    try:
        from cdmw.core.texture_native import (
            directxtex_preview_result_key,
            ensure_directxtex_dds_preview_pngs,
        )
    except Exception:  # noqa: BLE001
        return {}

    jobs: list[dict[str, object]] = []
    requested: dict[_DdsRequest, str] = {}

    materials_iter = (
        resolved_materials
        if resolved_materials is not None
        else [interchange_material(submesh) for submesh in tuple(submeshes or ())]
    )
    for material in materials_iter:
        for key, info in material.get("textures", {}).items():
            reference = str(info.get("path", "") or "")
            if not reference:
                continue
            path = Path(reference)
            candidates = [path] if path.is_absolute() else [output_dir / path] + ([source_dir / path] if source_dir else [])
            source = next((candidate for candidate in candidates if candidate.is_file()), None)
            if source is None or source.suffix.lower() != ".dds":
                continue
            is_normal = key == "normalTexture"
            resolved = source.expanduser().resolve()
            decode_limit = _dds_decode_limit(resolved, key, max_dimension)
            req_key = (str(resolved), is_normal, decode_limit)
            if req_key in requested:
                continue
            slot_kind = "normal" if is_normal else "base"
            normal_space = "green_up" if is_normal else "directx"
            job_key = directxtex_preview_result_key(
                resolved,
                max_dimension=decode_limit,
                slot_kind=slot_kind,
                srgb="auto",
                normal_space=normal_space,
                requested_mip=0,
                output_pixel_type="rgba8",
            )
            requested[req_key] = job_key
            jobs.append(
                {
                    "dds_path": str(resolved),
                    "max_dimension": decode_limit,
                    "slot_kind": slot_kind,
                    "srgb": "auto",
                    "normal_space": normal_space,
                    "requested_mip": 0,
                    "output_pixel_type": "rgba8",
                }
            )

    if not jobs:
        return {}
    try:
        results = ensure_directxtex_dds_preview_pngs(jobs, include_job_keys=True)
    except Exception:  # noqa: BLE001 - fall back to per-texture decoding on helper unavailability
        return {}
    decoded: dict[_DdsRequest, Path] = {}
    for req_key, job_key in requested.items():
        out_path = results.get(job_key)
        if out_path is not None and Path(out_path).is_file():
            decoded[req_key] = Path(out_path)
    return decoded


def _write_working_png(image, target: Path, max_dimension: int, *, color: bool) -> None:
    from PIL import Image

    size = limited_size(*image.size, max_dimension)
    if size != image.size:
        if color:
            image = image.resize(size, Image.Resampling.LANCZOS)
        else:
            # Alpha can be a fourth independent data channel. Premultiplication
            # would erase normals or roughness wherever that channel is zero.
            image = Image.merge("RGBA", [
                image.getchannel(band).resize(size, Image.Resampling.BOX) for band in "RGBA"
            ])
    encoded = io.BytesIO()
    image.save(encoded, format="PNG", compress_level=1)
    atomic_write_bytes(target, encoded.getvalue())


def _publish_working_png(
    source: Path, raw: bytes, target: Path, slot: str, max_dimension: int,
    predecoded_dds: Mapping[_DdsRequest, Path] | None,
) -> None:
    from PIL import Image

    color = slot in _COLOR_SLOTS
    is_normal = slot == "normalTexture"
    is_dds = source.suffix.lower() == ".dds"
    decode_limit = _dds_decode_limit(source, slot, max_dimension) if is_dds else 0
    batch_png = None
    if is_dds and predecoded_dds:
        batch_png = predecoded_dds.get((str(source.resolve()), is_normal, decode_limit))
    if batch_png is None or not batch_png.is_file():
        decoded = _decode_non_png_to_rgba(source, raw, is_normal=is_normal, max_dimension=decode_limit)
        _write_working_png(decoded, target, max_dimension, color=color)
        return

    reconstruct = is_normal and _is_two_channel_dds(source)
    if reconstruct or max_dimension:
        with Image.open(batch_png) as image:
            if reconstruct or max(image.size) > max_dimension:
                decoded = image.convert("RGBA")
                if reconstruct:
                    decoded = _with_reconstructed_normal_z(decoded)
                _write_working_png(decoded, target, max_dimension, color=color)
                return
    atomic_write_bytes(target, batch_png.read_bytes())


def prepare_interchange_material(
    submesh,
    output_dir: Path,
    source_dir: Path | None = None,
    *,
    predecoded_dds: Mapping[_DdsRequest, Path] | None = None,
    written_png_modes: dict[Path, bool] | None = None,
    resolved_material: dict | None = None,
    derive_orm_channels: bool = True,
    max_dimension: int = 0,
) -> tuple[dict, list[str], list[str]]:
    """Keep the original for round trips and bind only working images to the mesh."""
    from PIL import Image

    material = (copy.deepcopy(resolved_material) if resolved_material is not None
                else interchange_material(submesh, bake_max_size=max_dimension or None))
    material["_cdmw_texture_sources"] = {}
    companions, missing = [], []
    tex_dir = output_dir / "textures"
    for key, info in material.get("textures", {}).items():
        reference = str(info.get("path", "") or "")
        if not reference:
            continue
        path = Path(reference)
        candidates = [path] if path.is_absolute() else [output_dir / path] + ([source_dir / path] if source_dir else [])
        source = next((candidate for candidate in candidates if candidate.is_file()), None)
        if source is None:
            missing.append(f"{submesh.material or submesh.name}: {key}: {reference}")
            info["missing"] = True
            continue
        raw = source.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()[:12]
        safe_stem = "".join(c if c.isalnum() or c in "-_" else "_" for c in source.stem)[:70] or "texture"
        suffix_low = source.suffix.lower()
        direct = suffix_low in {".png", ".jpg", ".jpeg"}
        color = key in _COLOR_SLOTS
        is_normal = key == "normalTexture"
        target = tex_dir / f"{safe_stem}-{digest}{suffix_low}"
        resize_direct = False
        if direct and max_dimension:
            with Image.open(io.BytesIO(raw)) as image:
                resize_direct = max(image.size) > max_dimension
            if resize_direct:
                target = tex_dir / "originals" / target.name
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.resolve() != source.resolve():
            if not (target.is_file() and target.stat().st_size == len(raw)):
                atomic_write_bytes(target, raw)
        companions.append(str(target))
        info["original_reference"] = reference
        info["original_path"] = target.relative_to(output_dir).as_posix()
        material["_cdmw_texture_sources"][reference] = info["original_path"]
        if not direct or resize_direct:
            mode = "normal" if is_normal else "color" if color else "data"
            png_target = (tex_dir / f"{target.stem}-{mode}-{max_dimension}.png" if max_dimension
                          else target.with_suffix(".png"))
            can_reuse = png_target.is_file() and (
                written_png_modes is None or written_png_modes.get(png_target, is_normal) == is_normal
            )
            if not can_reuse:
                _publish_working_png(source, raw, png_target, key, max_dimension, predecoded_dds)
            if written_png_modes is not None:
                written_png_modes[png_target] = is_normal
            target = png_target
            companions.append(str(target))
            if is_normal and suffix_low == ".dds":
                info["normal_space"] = "opengl"
        info["path"] = target.relative_to(output_dir).as_posix()
    packed = material.get("textures", {}).get("metallicRoughnessTexture", {})
    if derive_orm_channels and packed.get("path") and not packed.get("missing"):
        needed_channels: list[tuple[str, str, Path]] = []
        packed_file = output_dir / packed["path"]
        packed_stem = Path(packed["path"]).stem
        for key, channel in (("roughnessTexture", "G"), ("metallicTexture", "B")):
            if key in material["textures"]:
                continue
            target = packed_file.with_name(f"{packed_stem}-{channel}.png")
            if target.is_file():
                companions.append(str(target))
                material["textures"][key] = {
                    "path": target.relative_to(output_dir).as_posix(),
                    "texCoord": int(packed.get("texCoord", 0)),
                    "derived": True,
                }
            else:
                needed_channels.append((key, channel, target))
        if needed_channels:
            from PIL import Image

            with Image.open(packed_file) as image:
                rgb = image.convert("RGB")
                for key, channel, target in needed_channels:
                    encoded = io.BytesIO()
                    rgb.getchannel(channel).save(encoded, format="PNG", compress_level=1)
                    atomic_write_bytes(target, encoded.getvalue())
                    companions.append(str(target))
                    material["textures"][key] = {
                        "path": target.relative_to(output_dir).as_posix(),
                        "texCoord": int(packed.get("texCoord", 0)),
                        "derived": True,
                    }
    companions.extend(_pack_standard_textures(material, output_dir))
    return material, companions, missing


def portable_texture_sources(material):
    return dict(material.get("_cdmw_texture_sources", {})) | {info["original_reference"]: info["original_path"]
            for info in material.get("textures", {}).values()
            if info.get("original_reference") and info.get("original_path")}


def resolve_companion_material_paths(payload, folder):
    """Resolve protected source maps from the portable package after a move."""
    sources = payload.get("interchange_texture_sources", {})
    entries = list(payload.get("submeshes", []))
    entries.extend(part for lod in payload.get("lods", []) for part in lod.get("submeshes", []))
    for entry in entries:
        for info in entry.get("interchange_material", {}).get("textures", {}).values():
            reference = str(info.get("path", ""))
            portable = sources.get(reference)
            if portable:
                path = (folder / portable).resolve()
                if not path.is_relative_to(folder.resolve()):
                    raise ValueError("Companion texture path escapes the exported package.")
                info["path"] = str(path)


def restore_companion_material(incoming, protected):
    """Recover omitted channels while keeping imported material edits authoritative."""
    result = copy.deepcopy(incoming)
    for key, value in protected.items():
        if key not in result:
            result[key] = copy.deepcopy(value)
        elif isinstance(value, dict) and isinstance(result[key], dict):
            if key == "textures":
                # A present binding may be an intentional texture/UV edit.
                for slot, binding in value.items():
                    result[key].setdefault(slot, copy.deepcopy(binding))
            else:
                result[key] = restore_companion_material(result[key], value)
    return result


def companion_material_slots(material):
    """Use recovered authored maps in the existing preview/import material path."""
    from cdmw.models import PreviewMaterialParameterInput
    from .scene_material_audit import SceneMaterialTextureSlot
    kinds = {"baseColorTexture": ("base", "base"), "normalTexture": ("normal", "normal"),
             "metallicRoughnessTexture": ("material", "metallic_roughness"),
             "emissiveTexture": ("emissive", "emissive"), "occlusionTexture": ("occlusion", "ao"),
             "roughnessTexture": ("roughness", "roughness"), "metallicTexture": ("metalness", "metallic"),
             "specularTexture": ("specular", "specular"), "opacityTexture": ("opacity", "opacity")}
    slots = []
    for key, info in material.get("textures", {}).items():
        if key not in kinds or not info.get("path") or info.get("missing") or not Path(info["path"]).is_file():
            continue
        kind, subtype = kinds[key]
        uv = info.get("extensions", {}).get("KHR_texture_transform", {})
        transform = (*uv.get("offset", (0, 0)), *uv.get("scale", (1, 1)), uv.get("rotation", 0)) if uv else ()
        parameters = ()
        if key == "normalTexture":
            scale = float(info.get("scale", 1))
            parameters = (PreviewMaterialParameterInput(parameter_kind="float", parameter_name="_gltfTextureScale",
                                                        value=str(scale), numeric_value=scale),)
        slots.append(SceneMaterialTextureSlot(slot_kind=kind, path=str(info["path"]), parameter_name="_" + key,
                     semantic_type=kind, semantic_subtype=subtype, texcoord=int(uv.get("texCoord", info.get("texCoord", 0))),
                     transform=transform, packed_channels=("occlusion", "roughness", "metallic") if kind == "material" else (),
                     srgb_mode="srgb" if kind in {"base", "emissive"} else "linear", parameters=parameters,
                     source="cdmw_companion"))
    return slots


def restore_companion_texture_inputs(submesh, incoming_material):
    from .scene_material_audit import _apply_scene_material_slots_to_submesh
    existing = incoming_material.get("textures", {})
    missing = {key: info for key, info in submesh.interchange_material.get("textures", {}).items() if key not in existing}
    slots = companion_material_slots({"textures": missing})
    _apply_scene_material_slots_to_submesh(submesh, slots, confidence="cdmw_companion")


def _pack_standard_textures(material: dict, output_dir: Path) -> list[str]:
    """Represent separate scalar maps in glTF's packed channels without loss."""
    from PIL import Image
    textures = material.get("textures", {})
    files = []
    def resolved(key):
        info = textures.get(key, {})
        return info if info.get("path") and not info.get("missing") else None
    def compatible(infos):
        bindings = {(int(i.get("texCoord", 0)), json.dumps(i.get("extensions", {}), sort_keys=True)) for i in infos}
        if len(bindings) > 1:
            raise ValueError("Separate material maps use different UV bindings; they cannot share a packed texture.")
    def image(info):
        with Image.open(output_dir / info["path"]) as source:
            return source.convert("RGBA")
    def publish(name, packed, infos):
        encoded = io.BytesIO()
        packed.save(encoded, format="PNG", compress_level=1)
        raw = encoded.getvalue()
        path = output_dir / "textures" / f"{name}-{hashlib.sha256(raw).hexdigest()[:12]}.png"
        atomic_write_bytes(path, raw)
        files.append(str(path))
        info = {k: copy.deepcopy(v) for k, v in infos[0].items() if k in {"texCoord", "extensions", "sampler"}}
        info["path"] = path.relative_to(output_dir).as_posix()
        return info
    rough, metal = resolved("roughnessTexture"), resolved("metallicTexture")
    if not resolved("metallicRoughnessTexture") and (rough or metal):
        infos = [i for i in (rough, metal) if i]
        compatible(infos)
        images = [image(i) for i in infos]
        size = (max(i.width for i in images), max(i.height for i in images))
        white = Image.new("L", size, 255)
        def scalar(info):
            return image(info).getchannel("R").resize(size) if info else white
        textures["metallicRoughnessTexture"] = publish("metallic-roughness", Image.merge("RGB", (white, scalar(rough), scalar(metal))), infos)
    opacity, base = resolved("opacityTexture"), resolved("baseColorTexture")
    if opacity:
        infos = [i for i in (base, opacity) if i]
        compatible(infos)
        alpha = image(opacity).getchannel("R")
        if opacity.get("invert"):
            from PIL import ImageOps
            alpha = ImageOps.invert(alpha)
        rgba = image(base) if base else Image.new("RGBA", alpha.size, (255, 255, 255, 255))
        from PIL import ImageChops
        rgba.putalpha(ImageChops.multiply(rgba.getchannel("A"), alpha.resize(rgba.size)))
        textures["baseColorTexture"] = publish("base-opacity", rgba, infos)
        # The original opacity input remains on disk and in the source sidecar;
        # the packed base alpha now carries its contribution exactly once.
        textures.pop("opacityTexture", None)
        if material.get("alphaMode", "OPAQUE") == "OPAQUE":
            material["alphaMode"] = "BLEND"
    return files


def material_fbx_payload(material: dict) -> dict:
    """Blender's FBX reader recognises these legacy material properties."""
    pbr = material.get("pbrMetallicRoughness", {})
    color = list(pbr.get("baseColorFactor", (0.8, 0.8, 0.8, 1.0)))
    roughness = _number(pbr.get("roughnessFactor"), 0.5)
    emission = list(material.get("emissiveFactor", (0.0, 0.0, 0.0)))
    strength = material.get("extensions", {}).get("KHR_materials_emissive_strength", {}).get("emissiveStrength", 1.0)
    return {"diffuse_color": color[:3], "opacity": color[3] if len(color) > 3 else 1.0,
            "metallic": _number(pbr.get("metallicFactor"), 0.0), "roughness": roughness,
            "emissive_color": emission, "emissive_factor": _number(strength, 1.0),
            "normal_strength": _number(material.get("textures", {}).get("normalTexture", {}).get("scale"), 1.0),
            "textures": [dict(info, semantic=key) for key, info in material.get("textures", {}).items()
                         if info.get("path") and not info.get("missing")]}


def prepare_legacy_material(material: dict, output_dir: Path) -> tuple[dict, list[str]]:
    """Bake factors that Blender's OBJ/FBX readers ignore on linked textures.

    Original images and the authored definition remain in the companion.
    Colour factors multiply linear colour, while scalar/alpha maps are linear.
    """
    from PIL import Image
    material = copy.deepcopy(material)
    pbr = material.setdefault("pbrMetallicRoughness", {})
    textures = material.setdefault("textures", {})
    files = []
    rgba = list(pbr.get("baseColorFactor", (1.0, 1.0, 1.0, 1.0)))
    emission = list(material.get("emissiveFactor", (0, 0, 0)))
    # Keep intensity above one as a material property, not clipped pixels.
    factors = {"baseColorTexture": rgba, "emissiveTexture": emission + [1.0],
               "roughnessTexture": [pbr.get("roughnessFactor", 1.0)] * 4,
               "metallicTexture": [pbr.get("metallicFactor", 1.0)] * 4}
    for key, values in factors.items():
        info = textures.get(key, {})
        if not info.get("path") or info.get("missing"):
            continue
        source = output_dir / info["path"]
        with Image.open(source) as loaded:
            has_alpha = loaded.mode in {"RGBA", "LA", "PA"} or (loaded.mode == "P" and "transparency" in loaded.info)
            image = loaded.convert("RGBA")
        is_base = key == "baseColorTexture"
        alpha_mode = material.get("alphaMode", "OPAQUE")
        needs_alpha_strip = False
        if is_base and alpha_mode == "OPAQUE":
            if has_alpha and image.getchannel("A").getextrema() != (255, 255):
                image.putalpha(255)
                needs_alpha_strip = True
            values = values[:3] + [1.0]
        all_unity = all(abs(float(f) - 1.0) <= 1e-6 for f in values)
        if not all_unity or needs_alpha_strip:
            channels = dict(zip("RGBA", image.split()))
            for channel, factor in zip("RGBA", values):
                if abs(float(factor) - 1.0) <= 1e-6:
                    continue
                color = key in {"baseColorTexture", "emissiveTexture"} and channel != "A"
                def scale(value):
                    value /= 255.0
                    if color:
                        value = value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
                    value = max(0.0, min(1.0, value * float(factor)))
                    if color:
                        value = value * 12.92 if value <= 0.0031308 else 1.055 * value ** (1.0 / 2.4) - 0.055
                    return round(value * 255)
                channels[channel] = channels[channel].point([scale(i) for i in range(256)])
            image = Image.merge("RGBA", tuple(channels[channel] for channel in "RGBA"))
            token = hashlib.sha256(json.dumps(values).encode()).hexdigest()[:10]
            target = source.with_name(f"{source.stem}-legacy-{token}.png")
            encoded = io.BytesIO()
            image.save(encoded, format="PNG")
            atomic_write_bytes(target, encoded.getvalue())
            files.append(str(target))
            info["path"] = target.relative_to(output_dir).as_posix()
        else:
            target = source
        if is_base:
            pbr["baseColorFactor"] = [1.0] * 4
            if alpha_mode != "OPAQUE":
                alpha_path = target.with_name(target.stem + "-alpha.png")
                alpha = image.getchannel("A")
                alpha_rgba = Image.merge("RGBA", (alpha, alpha, alpha, alpha))
                encoded = io.BytesIO()
                alpha_rgba.save(encoded, format="PNG")
                atomic_write_bytes(alpha_path, encoded.getvalue())
                files.append(str(alpha_path))
                textures["opacityTexture"] = {"path": alpha_path.relative_to(output_dir).as_posix(), "texCoord": info.get("texCoord", 0)}
        elif key == "emissiveTexture":
            material["emissiveFactor"] = [1.0] * 3
        else:
            pbr["roughnessFactor" if key == "roughnessTexture" else "metallicFactor"] = 1.0
    return material, files


def interchange_report(mesh, format_name: str, *, missing=(), resolved_skeleton=False) -> dict:
    """Describe actual channels and format restrictions, including absent assets."""
    omitted = []
    if format_name == "obj":
        for title, present in (("skeleton and skin weights", any(s.bone_indices for s in mesh.submeshes)),
                               ("morph targets", any(s.morph_targets for s in mesh.submeshes)),
                               ("additional UV sets", any(len(s.uv_sets) > 1 for s in mesh.submeshes)),
                               ("vertex colors", any(s.vertex_colors for s in mesh.submeshes))):
            if present:
                omitted.append(title)
    if format_name != "glb":
        if getattr(mesh, "interchange_nodes", None):
            omitted.append("mesh scene hierarchy (retained in the CDMW companion)")
        if getattr(mesh, "interchange_animations", None):
            omitted.append("animation clips (retained in the CDMW companion)")
        omitted.append("exact PBR material extensions, samplers and texture transforms (retained in the CDMW companion)")
        if any("occlusionTexture" in interchange_material(s).get("textures", {}) for s in mesh.submeshes):
            omitted.append("occlusion texture shader binding (image retained)")
        if any(int(info.get("texCoord", 0)) != 0 for s in mesh.submeshes
               for info in interchange_material(s).get("textures", {}).values()):
            omitted.append("texture shader selection of extra UV sets (retained in the CDMW companion)")
    resolved = resolved_skeleton or bool(getattr(mesh, "interchange_skeleton", None)) or any(s.interchange_skin for s in mesh.submeshes)
    if format_name in {"glb", "fbx"} and any(s.bone_indices for s in mesh.submeshes) and not resolved:
        omitted.append("unresolved skeleton and skin binding (source weights retained in the CDMW companion)")
    return {"format": format_name, "missing_textures": list(missing), "omitted_from_interchange": omitted,
            "game_metadata": "retained in CDMW sidecar; keep it beside the edited file",
            "animation_data": "embedded" if format_name == "glb" else "retained in CDMW companion",
            "animation_editing": "unsupported"}


def interchange_metadata_payload(submesh, *, resolved_material: Mapping[str, object] | None = None):
    mat_payload = (
        copy.deepcopy(dict(resolved_material))
        if resolved_material is not None
        else interchange_material(submesh)
    )
    return {"channel_presence": {"uv0": bool(submesh.uvs), "normals": bool(submesh.normals), "tangents": bool(submesh.tangents)},
            "interchange_material": mat_payload,
            "interchange_vertices": [list(v) for v in submesh.vertices],
            "interchange_faces": [list(f) for f in submesh.faces],
            "interchange_uv_sets": {str(k): [list(row) for row in rows] for k, rows in submesh.uv_sets.items()},
            "interchange_vertex_colors": [list(row) for row in submesh.vertex_colors],
            "interchange_morph_targets": {name: [list(row) for row in rows] for name, rows in submesh.morph_targets.items()},
            "interchange_morph_normals": {name: [list(row) for row in rows] for name, rows in submesh.morph_normals.items()},
            "interchange_morph_tangents": {name: [list(row) for row in rows] for name, rows in submesh.morph_tangents.items()},
            "interchange_morph_weights": dict(submesh.morph_weights),
            "interchange_bone_indices": [list(row) for row in submesh.bone_indices],
            "interchange_bone_weights": [list(row) for row in submesh.bone_weights],
            "interchange_node_index": int(getattr(submesh, "interchange_node_index", -1)),
            "interchange_transform": list(getattr(submesh, "interchange_transform", ())),
            "interchange_skin": copy.deepcopy(submesh.interchange_skin)}
