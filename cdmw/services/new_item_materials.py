"""The plain-PBR material route of the New Item Studio.

The Builder's Full Import gives an imported model the template's layered material,
which the game then draws its own detail layers over. This route rewrites the
wrappers the import owns into the game's texture-driven `SkinnedMeshStandard`
(`SkinnedMeshEmissive` where the source glows), see
:mod:`cdmw.core.pac_xml_standard_material`, and gives them a real `_sp` map (G
roughness, B metalness) encoded from the source's metallic/roughness texture when
the source is known, else the Builder's material mask (same channel layout, but its
roughness was clamped towards matte).

`ModelFiles` in, `ModelFiles` out; nothing here reads or writes an archive.
"""

from __future__ import annotations

import copy
import hashlib
import re
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Dict, Mapping, Optional, Tuple

from cdmw.core.pac_xml_standard_material import (
    PacXmlMaterialError,
    PlainMaterial,
    find_material_wrappers,
    rewrite_materials,
)
from cdmw.domain.new_item.spec import MaterialRoute
from cdmw.services.new_item_planning import ModelFiles, NewItemPlanError

if TYPE_CHECKING:
    from cdmw.modding.material_replacer import ReplacementTextureSlot

_BASE_NAME_RE = re.compile(r"(_basecolor|_base_[0-9a-f]+)?\.dds$", re.I)
_BOM = "\ufeff"


@dataclass(frozen=True, slots=True)
class SourceMaterialTextures:
    """The source textures of one material, by role, as files on disk, and the
    scalar factors that stand in for a map the source does not carry."""

    name: str
    base: Optional[Path] = None
    normal: Optional[Path] = None
    #: the metallic/roughness map (glTF: G roughness, B metalness, the `_sp` layout)
    material: Optional[Path] = None
    emissive: Optional[Path] = None
    #: `#RRGGBBAA` from a glTF `emissiveFactor`, for a material that glows with no map
    emissive_color: str = ""
    #: the glTF's emissive strength. The shipped weapons' own `_emissiveIntensity` is
    #: 1.00 at the median (27 of the 32 that state one round to 1), so this carries across
    #: as it stands rather than through a scale nobody measured.
    emissive_intensity: float = 1.0
    #: glTF `roughnessFactor` / `metallicFactor` (1.0 when a glTF says nothing; an
    #: OBJ/DAE without Pr/Pm is rough 0.5, non-metal); without a map they become a solid `_sp`
    roughness_factor: float = 1.0
    metallic_factor: float = 1.0
    #: Separate scalar maps (OBJ/MTL and other scene formats), sampled from R.
    roughness: Optional[Path] = None
    metallic: Optional[Path] = None
    alpha_mode: str = ""
    alpha_cutoff: float = 0.5
    double_sided: bool = False
    #: An atlas retains the authored materials and their exact output UV regions.
    atlas_section: object = None
    atlas_sources: Tuple[SourceMaterialTextures, ...] = ()
    #: Authored glTF transmission metadata; it does not opt into experimental glass.
    transmission_factor: float = 0.0
    #: Uncompressed source and its factors, before the Builder's template DDS encode.
    base_slot: Optional[ReplacementTextureSlot] = None


@dataclass(frozen=True, slots=True)
class PlainPbrRoute:
    files: ModelFiles
    #: submesh names rewritten
    rewritten: Tuple[str, ...]
    #: one line per rewritten wrapper, for the plan summary
    lines: Tuple[str, ...]
    warnings: Tuple[str, ...] = ()
    #: new `_sp` files this route encoded, game-relative
    encoded: Tuple[str, ...] = field(default_factory=tuple)


def source_materials_from_import(result: object, scene: object) -> Dict[str, SourceMaterialTextures]:
    """target submesh name (casefolded) -> the source material's textures.

    Read from the Builder result's source-owned draw sections (target submesh ->
    source material name) and the scene import's material bindings (material name
    -> texture slots). Other scene formats carry these slots directly on their
    submesh inputs. Missing source ownership falls back to the Builder's masks.
    """

    from cdmw.modding.scene_material_audit import ImportedMaterialBinding
    from cdmw.modding.material_replacer import group_replacement_texture_sets
    from cdmw.modding.material_source_driven import _specular_glossiness_runtime_base_slot

    bindings = {}
    mesh = getattr(scene, "mesh", None)
    submeshes = tuple(getattr(mesh, "submeshes", ()) or ())
    texture_sets = group_replacement_texture_sets(getattr(scene, "discovered_texture_files", ()), obj_mesh=mesh)
    material_bindings = list(getattr(scene, "material_bindings", ()) or ())
    covered = {getattr(binding, "submesh_index", -1) for binding in material_bindings}
    # OBJ/DAE attach the same authored slots and parameters to their submeshes.
    # They must reach the route even without the glTF-specific binding collection.
    scene_bindings = set()
    for index, submesh in enumerate(submeshes):
        if index not in covered and getattr(submesh, "material", ""):
            texture_slots = list(getattr(submesh, "texture_slots", ()) or ())
            for texture_input in tuple(getattr(submesh, "preview_material_texture_inputs", ()) or ()):
                source_path = (
                    getattr(texture_input, "source_texture_path", "")
                    or getattr(texture_input, "source_dds_path", "")
                    or getattr(texture_input, "preview_texture_path", "")
                )
                if source_path:
                    texture_slots.append((texture_input.slot_kind, Path(source_path)))
            scene_bindings.add(index)
            material_bindings.append(ImportedMaterialBinding(
                material_name=submesh.material, submesh_index=index,
                texture_slots=tuple(texture_slots),
                alpha_mode=str(getattr(submesh, "preview_alpha_mode", "") or ""),
                double_sided=bool(getattr(submesh, "preview_double_sided", False)),
            ))
    for binding in material_bindings:
        name = str(getattr(binding, "material_name", "") or "")
        slots = {
            "alpha_mode": str(getattr(binding, "alpha_mode", "") or "").upper(),
            "double_sided": bool(getattr(binding, "double_sided", False)),
        }
        texture_set = texture_sets.get(name.lower())
        if texture_set is not None:
            slots["base_slot"] = _specular_glossiness_runtime_base_slot(texture_set) or texture_set.slots.get("base")
        # the scalar factors the importer keeps on the submesh's preview parameters
        index = int(getattr(binding, "submesh_index", -1))
        if 0 <= index < len(submeshes):
            for parameter in tuple(getattr(submeshes[index], "preview_material_parameters", ()) or ()):
                pname = str(getattr(parameter, "parameter_name", "") or "")
                raw = str(getattr(parameter, "value", "") or "")
                # A glTF material can glow with no map at all: an emissiveFactor is a
                # colour and the importer keeps it here beside the scalar factors. The
                # axe's blue gems are exactly that, and reading only the maps left them
                # to fall back on their dark base colour -- black in game.
                if pname == "_emissiveColor" and raw.startswith("#"):
                    hexed = raw[1:]
                    if len(hexed) == 6:
                        slots["emissive_color"] = f"#{hexed.upper()}FF"
                    elif len(hexed) == 8:
                        slots["emissive_color"] = f"#{hexed.upper()}"
                    continue
                try:
                    value = float(raw)
                except (TypeError, ValueError):
                    continue
                if pname == "_roughnessFactor":
                    slots["roughness_factor"] = max(0.0, min(1.0, value))
                elif pname == "_metallicFactor":
                    slots["metallic_factor"] = max(0.0, min(1.0, value))
                elif pname == "_emissiveIntensity":
                    slots["emissive_intensity"] = max(0.0, value)
                elif pname == "_gltfAlphaCutoff":
                    slots["alpha_cutoff"] = max(0.0, min(1.0, value))
                elif pname == "_transmissionFactor":
                    slots["transmission_factor"] = value
        for slot_kind, path in tuple(getattr(binding, "texture_slots", ()) or ()):
            kind = str(slot_kind or "").strip().lower()
            candidate = Path(str(path))
            if kind in {"base", "basecolor", "base_color", "albedo", "diffuse"} and candidate.is_file():
                slots.setdefault("base", candidate)
            elif kind in {"normal"} and candidate.is_file():
                slots.setdefault("normal", candidate)
            elif kind in {"material", "metallic_roughness", "metallicroughness", "pbr", "orm"} and candidate.is_file():
                slots.setdefault("material", candidate)
            elif kind in {"emissive", "emission"}:
                if not candidate.is_file():
                    raise NewItemPlanError(f"{name}: the declared emissive texture is unavailable: {candidate}")
                slots.setdefault("emissive", candidate)
            elif kind in {"roughness"} and candidate.is_file():
                slots.setdefault("roughness", candidate)
            elif kind in {"metallic", "metalness"} and candidate.is_file():
                slots.setdefault("metallic", candidate)
        if int(getattr(binding, "submesh_index", -1)) in scene_bindings:
            # glTF's factors default to 1.0 and scale their maps. An MTL or DAE
            # material that states no Pr/Pm is a plain dielectric (as the preview
            # draws it), while a map it does give is used as authored.
            from cdmw.rendering.crimson_shader_registry import PREVIEW_DEFAULT_METALNESS, PREVIEW_DEFAULT_ROUGHNESS
            packed = "material" in slots
            slots.setdefault("roughness_factor", 1.0 if packed or "roughness" in slots else PREVIEW_DEFAULT_ROUGHNESS)
            slots.setdefault("metallic_factor", 1.0 if packed or "metallic" in slots else PREVIEW_DEFAULT_METALNESS)
        if name:
            key = name.casefold()
            candidate = SourceMaterialTextures(name=name, **slots)
            existing = bindings.get(key)
            if existing is None:
                bindings[key] = candidate
            else:
                merged_rough = existing.roughness or candidate.roughness
                merged_metal = existing.metallic or candidate.metallic
                merged_mat = existing.material or candidate.material
                bindings[key] = replace(
                    existing,
                    base=existing.base or candidate.base,
                    normal=existing.normal or candidate.normal,
                    material=merged_mat,
                    emissive=existing.emissive or candidate.emissive,
                    emissive_color=existing.emissive_color or candidate.emissive_color,
                    emissive_intensity=(
                        existing.emissive_intensity
                        if existing.emissive_intensity != 1.0
                        else candidate.emissive_intensity
                    ),
                    roughness=merged_rough,
                    metallic=merged_metal,
                    roughness_factor=(
                        1.0
                        if (merged_mat or merged_rough) and existing.roughness_factor != 1.0 and candidate.roughness_factor == 1.0
                        else existing.roughness_factor
                    ),
                    metallic_factor=(
                        1.0
                        if (merged_mat or merged_metal) and existing.metallic_factor != 1.0 and candidate.metallic_factor == 1.0
                        else existing.metallic_factor
                    ),
                    alpha_mode=existing.alpha_mode or candidate.alpha_mode,
                    double_sided=existing.double_sided or candidate.double_sided,
                    transmission_factor=existing.transmission_factor or candidate.transmission_factor,
                    base_slot=existing.base_slot or candidate.base_slot,
                )
    out: Dict[str, SourceMaterialTextures] = {}
    for section in tuple(getattr(result, "source_owned_output_draw_sections", ()) or ()):
        target = str(getattr(section, "target_submesh_name", "") or "").casefold()
        source = str(getattr(section, "source_material_name", "") or "").casefold()
        rects = tuple(getattr(section, "atlas_rects", ()) or ())
        if target and rects:
            names = tuple(str(rect.source_material_name).casefold() for rect in rects)
            missing = [name for name in names if name not in bindings]
            if missing:
                raise NewItemPlanError(f"{target}: source materials for the baked atlas are unavailable: {', '.join(missing)}")
            out[target] = SourceMaterialTextures(
                name=str(getattr(section, "atlas_material_name", "") or source),
                atlas_section=section, atlas_sources=tuple(bindings[name] for name in names),
            )
        elif target and source in bindings:
            out.setdefault(target, bindings[source])
    return out


def _sp_path_for(base_path: str, source_name: str) -> str:
    """Keep distinct source materials separate even when their base texture is shared."""

    folder, _, name = base_path.replace("\\", "/").rpartition("/")
    if _BASE_NAME_RE.search(name):
        new_name = _BASE_NAME_RE.sub("_sp.dds", name, count=1)
    else:
        new_name = f"{name[:-4]}_sp.dds" if name.lower().endswith(".dds") else f"{name}_sp.dds"
    if source_name:
        identity = hashlib.sha256(source_name.casefold().encode("utf-8")).hexdigest()[:12]
        new_name = f"{new_name.removesuffix('_sp.dds')}_{identity}_sp.dds"
    return f"{folder}/{new_name}" if folder else new_name


def encode_sp_from_png(png: Path, *, on_log: Optional[Callable[[str], None]] = None) -> bytes:
    """Encode a metallic/roughness PNG as the game's `_sp` DDS (BC1, full mip chain).

    glTF packs roughness in G and metalness in B, which is the `_sp` layout, so those
    two channels go through unchanged; the shipped `_sp` textures carry 255 in R (a
    steel sword's guard reads 255/59/255, its handle 255/111/43), and a glTF map's R
    is occlusion or nothing, so R is set to 255 the way the game's own are.
    """

    from PIL import Image

    from cdmw.core.texture_native import encode_dds_with_directxtex
    from cdmw.domain.textures.output import material_dds_size, max_mips_for_size

    with Image.open(png) as image:
        width, height = material_dds_size(*image.size, "BC1_UNORM")
        rgb = image.convert("RGB")
    _red, green, blue = rgb.split()
    rgb = Image.merge("RGB", (Image.new("L", rgb.size, 255), green, blue))
    with tempfile.TemporaryDirectory(prefix="cdmw_new_item_sp_") as temp:
        prepared = Path(temp) / f"{png.stem}_sp.png"
        rgb.save(prepared)
        produced = Path(temp) / f"{png.stem}_sp.dds"
        report = encode_dds_with_directxtex(
            prepared, produced, dds_format="BC1_UNORM", width=width, height=height,
            mip_count=max_mips_for_size(width, height),
            source_color_policy="ignore_srgb_metadata", on_log=on_log,
        )
        if not report or not produced.is_file() or produced.stat().st_size == 0:
            raise NewItemPlanError(f"the DDS encoder produced nothing for {png.name}")
        return produced.read_bytes()


def encode_sp_from_factors(roughness: float, metallic: float, *, on_log: Optional[Callable[[str], None]] = None) -> bytes:
    """A solid `_sp` (16x16, BC1, full mips) from glTF `roughnessFactor` and `metallicFactor`,
    for a source material with no metallic/roughness map (the Buster Sword's, factors only)."""

    from PIL import Image

    from cdmw.core.texture_native import encode_dds_with_directxtex
    from cdmw.domain.textures.output import max_mips_for_size

    g = int(round(max(0.0, min(1.0, float(roughness))) * 255))
    b = int(round(max(0.0, min(1.0, float(metallic))) * 255))
    with tempfile.TemporaryDirectory(prefix="cdmw_new_item_sp_") as temp:
        prepared = Path(temp) / f"factors_r{g}_m{b}_sp.png"
        Image.new("RGB", (16, 16), (255, g, b)).save(prepared)
        produced = Path(temp) / f"factors_r{g}_m{b}_sp.dds"
        report = encode_dds_with_directxtex(
            prepared, produced, dds_format="BC1_UNORM", width=16, height=16,
            mip_count=max_mips_for_size(16, 16), source_color_policy="ignore_srgb_metadata",
            on_log=on_log,
        )
        if not report or not produced.is_file() or produced.stat().st_size == 0:
            raise NewItemPlanError("the DDS encoder produced nothing for the factor-only _sp")
        return produced.read_bytes()


def _encode_source_sp(source: SourceMaterialTextures, encode: Callable[[Path], bytes]) -> bytes:
    """glTF factors multiply a map as well as defining surfaces without one."""

    roughness = max(0.0, min(1.0, source.roughness_factor))
    metallic = max(0.0, min(1.0, source.metallic_factor))
    if source.material is not None and source.roughness is None and source.metallic is None and roughness == metallic == 1.0:
        return encode(source.material)

    from PIL import Image
    from cdmw.core.texture_native import open_image_with_dds_fallback

    maps = {}
    for role, path in (("material", source.material), ("roughness", source.roughness), ("metallic", source.metallic)):
        if path is not None:
            with open_image_with_dds_fallback(path, slot_kind="material") as image:
                maps[role] = image.convert("RGB")
    size = (max(image.width for image in maps.values()), max(image.height for image in maps.values()))
    packed = maps.get("material")
    rgb = packed.resize(size, Image.Resampling.BILINEAR) if packed is not None else Image.new("RGB", size, "white")
    red, green, blue = rgb.split()
    if "roughness" in maps:
        green = maps["roughness"].resize(size, Image.Resampling.BILINEAR).getchannel("R")
    if "metallic" in maps:
        blue = maps["metallic"].resize(size, Image.Resampling.BILINEAR).getchannel("R")
    green = green.point([round(value * roughness) for value in range(256)])
    blue = blue.point([round(value * metallic) for value in range(256)])
    with tempfile.TemporaryDirectory(prefix="cdmw_new_item_sp_factors_") as temp:
        prepared = Path(temp) / "source_sp.png"
        Image.merge("RGB", (red, green, blue)).save(prepared)
        return encode(prepared)


def _encode_atlas_sp(source: SourceMaterialTextures, encode: Callable[[Path], bytes]) -> Optional[bytes]:
    """Bake a Plain PBR _sp atlas (R=255, G=roughness, B=metallic) directly from atlas_sources without matte clamping."""
    from PIL import Image
    from cdmw.core.texture_native import open_image_with_dds_fallback
    from cdmw.modding.material_atlas import (
        atlas_tile_layout,
        paste_atlas_tile_with_gutter,
        resize_atlas_tile,
    )

    section = getattr(source, "atlas_section", None)
    rects = tuple(getattr(section, "atlas_rects", ()) or ())
    atlas_sources = tuple(getattr(source, "atlas_sources", ()) or ())
    if section is None or not rects or not atlas_sources:
        return None
    parts_by_name = {part.name.casefold(): part for part in atlas_sources}
    tiles = []
    for rect in rects:
        part = parts_by_name.get(str(getattr(rect, "source_material_name", "") or "").casefold())
        if part is None:
            return None
        roughness = max(0.0, min(1.0, float(part.roughness_factor)))
        metallic = max(0.0, min(1.0, float(part.metallic_factor)))
        maps = {}
        for role, path in (("material", part.material), ("roughness", part.roughness), ("metallic", part.metallic)):
            if path is not None and Path(path).is_file():
                with open_image_with_dds_fallback(path, slot_kind="material") as image:
                    maps[role] = image.convert("RGB")
        if maps:
            size = (max(img.width for img in maps.values()), max(img.height for img in maps.values()))
            packed = maps.get("material")
            rgb = packed.resize(size, Image.Resampling.BILINEAR) if packed is not None else Image.new("RGB", size, "white")
            red, green, blue = rgb.split()
            if "roughness" in maps:
                green = maps["roughness"].resize(size, Image.Resampling.BILINEAR).getchannel("R")
            if "metallic" in maps:
                blue = maps["metallic"].resize(size, Image.Resampling.BILINEAR).getchannel("R")
            green = green.point([round(v * roughness) for v in range(256)])
            blue = blue.point([round(v * metallic) for v in range(256)])
            tile = Image.merge("RGBA", (Image.new("L", size, 255), green, blue, Image.new("L", size, 255)))
            for img in maps.values():
                img.close()
        else:
            tile = Image.new("RGBA", (16, 16), (255, round(roughness * 255), round(metallic * 255), 255))
        tiles.append((rect, tile))

    columns = max(1, round(1.0 / max(1e-6, min(float(getattr(rect, "width", 1.0) or 1.0) for rect in rects))))
    rows = max(1, round(1.0 / max(1e-6, min(float(getattr(rect, "height", 1.0) or 1.0) for rect in rects))))
    padding = int(getattr(section, "atlas_padding", 8) or 8)
    max_width = max((tile.width for _r, tile in tiles), default=16)
    max_height = max((tile.height for _r, tile in tiles), default=16)
    cell_width, content_width, gutter_x = atlas_tile_layout(max(16, max_width), 4096 // columns, padding)
    cell_height, content_height, gutter_y = atlas_tile_layout(max(16, max_height), 4096 // rows, padding)
    if not cell_width or not cell_height or columns * cell_width > 4096 or rows * cell_height > 4096:
        for _r, tile in tiles:
            tile.close()
        return None
    atlas = Image.new("RGBA", (columns * cell_width, rows * cell_height), (255, 128, 0, 255))
    try:
        for rect, tile in tiles:
            column = max(0, min(columns - 1, int(round(float(getattr(rect, "x", 0.0) or 0.0) * columns))))
            row = max(0, min(rows - 1, int(round(float(getattr(rect, "y", 0.0) or 0.0) * rows))))
            resized = resize_atlas_tile(tile, (content_width, content_height), "material_mask")
            paste_atlas_tile_with_gutter(
                atlas,
                resized,
                origin=(column * cell_width, (rows - 1 - row) * cell_height),
                gutter=(gutter_x, gutter_y),
            )
            resized.close()
            tile.close()
        with tempfile.TemporaryDirectory(prefix="cdmw_new_item_atlas_sp_") as temp:
            prepared = Path(temp) / "atlas_sp.png"
            atlas.convert("RGB").save(prepared)
            return encode(prepared)
    finally:
        atlas.close()


def _encode_source_emissive(source: SourceMaterialTextures, encode: Callable[[Path], Tuple[bytes, str]]) -> Tuple[bytes, str]:
    """Apply the authored colour multiplier before reducing RGB to game emission."""

    if not source.emissive_color or source.emissive_color.upper() == "#FFFFFFFF":
        return encode(source.emissive)
    from PIL import Image
    from cdmw.core.texture_native import open_image_with_dds_fallback

    factor = tuple(int(source.emissive_color[index:index + 2], 16) / 255.0 for index in (1, 3, 5))
    with open_image_with_dds_fallback(source.emissive, slot_kind="emissive") as image:
        channels = image.convert("RGB").split()
    adjusted = Image.merge("RGB", tuple(channel.point([round(value * scale) for value in range(256)]) for channel, scale in zip(channels, factor)))
    with tempfile.TemporaryDirectory(prefix="cdmw_new_item_emi_factor_") as temp:
        prepared = Path(temp) / "source_emissive.png"
        adjusted.save(prepared)
        return encode(prepared)


def _encode_atlas_emissive(
    source: SourceMaterialTextures, encode: Callable[[Path], Tuple[bytes, str]], glow: object,
) -> Optional[Tuple[bytes, str, float]]:
    """Bake authored emission into the geometry's atlas, with dark unlit regions."""

    from PIL import Image

    from cdmw.modding.material_profiles import get_complete_swap_material_profile
    from cdmw.modding.material_rebuilt_payloads import _bake_complete_swap_material_atlas_png
    from cdmw.modding.material_replacer import ReplacementTextureSet, ReplacementTextureSlot, TextureReplacementReport

    section = source.atlas_section
    selected = {str(name).casefold() for name in tuple(getattr(glow, "parts", ()) or ())}
    whole_atlas = str(section.target_submesh_name).casefold() in selected
    choices = []
    for part in source.atlas_sources:
        override = whole_atlas or part.name.casefold() in selected
        color = str(glow.hex_color()) if override else part.emissive_color or "#FFFFFFFF"
        strength = float(glow.intensity) if override else part.emissive_intensity
        emits = override or part.emissive is not None or (bool(part.emissive_color) and part.emissive_color[:7] != "#000000")
        choices.append((part, color, max(0.0, strength) if emits else 0.0, override))
    peak_strength = max((strength for _part, _color, strength, _override in choices), default=0.0)
    if peak_strength <= 0.0:
        return None

    from PIL import Image
    from cdmw.core.texture_native import open_image_with_dds_fallback

    with tempfile.TemporaryDirectory(prefix="cdmw_new_item_atlas_emi_") as temp:
        texture_sets = {}
        for index, (part, color, strength, override) in enumerate(choices):
            if part.emissive is not None:
                with open_image_with_dds_fallback(part.emissive, slot_kind="emissive") as original:
                    image = original.convert("RGB")
                if override:
                    # Match the separate-material route: keep the authored mask
                    # and its colour multiplier before applying an override hue.
                    import numpy as np
                    authored = part.emissive_color or "#FFFFFFFF"
                    factors = np.array([int(authored[offset:offset + 2], 16) / 255.0 for offset in (1, 3, 5)])
                    mask = np.rint(np.asarray(image) * factors).max(axis=2).astype(np.uint8)
                    image.close()
                    image = Image.fromarray(mask, mode="L").convert("RGB")
            else:
                image = Image.new("RGB", (16, 16), "white")
            factors = tuple(int(color[offset:offset + 2], 16) / 255.0 * strength / peak_strength for offset in (1, 3, 5))
            channels = image.split()
            adjusted = Image.merge("RGB", tuple(channel.point([round(value * factor) for value in range(256)])
                                                  for channel, factor in zip(channels, factors)))
            path = Path(temp) / f"part_{index}.png"
            adjusted.save(path)
            adjusted.close()
            image.close()
            texture_sets[part.name.casefold()] = ReplacementTextureSet(
                material_name=part.name, emissive_strength=1.0,
                slots={"emissive": ReplacementTextureSlot(part.name, "emissive", path)},
            )
        report = TextureReplacementReport()
        atlas = _bake_complete_swap_material_atlas_png(
            target_name=f"{section.target_submesh_name}_plain_emissive", rects=section.atlas_rects,
            texture_sets=texture_sets, slot_kind="emissive", padding=int(getattr(section, "atlas_padding", 8)),
            report=report, material_profile=get_complete_swap_material_profile("material_authority_detail_mask"),
        )
        if atlas is None or report.errors:
            raise NewItemPlanError(f"{source.name}: emissive atlas could not be preserved: {'; '.join(report.errors)}")
        data, color = encode(atlas)
        return data, color, peak_strength


def encode_emissive_from_png(png: Path, *, on_log: Optional[Callable[[str], None]] = None) -> Tuple[bytes, str]:
    """Encode an emissive PNG as the game's intensity map (BC4, the pixel's strongest
    channel, full mips) and return it with the `#RRGGBBFF` colour the lit pixels
    average to.

    The game's emissive is one intensity texture times one colour; a coloured
    source keeps its hue through the colour and its shape through the map. The map
    takes the strongest channel, not the luminance: a pure blue glow is as bright
    as a white one to the eye that reads it, and luminance would have made
    Frostmourne's runes a quarter as strong (seen in game 2026-08-18).
    """

    import numpy as np
    from PIL import Image

    from cdmw.core.texture_native import encode_dds_with_directxtex, open_image_with_dds_fallback
    from cdmw.domain.textures.output import material_dds_size, max_mips_for_size

    with open_image_with_dds_fallback(png, slot_kind="emissive") as image:
        width, height = image.size
        rgb = image.convert("RGB")
    pixels = np.asarray(rgb, dtype=np.float64).reshape(-1, 3)
    strength = pixels.max(axis=1)
    luminance = Image.fromarray(strength.reshape(height, width).astype(np.uint8), mode="L")
    # the colour: strength-weighted mean of the pixels that glow at all, scaled so
    # the strongest channel is full (the map carries the strength)
    weights = strength
    lit = weights > 0
    if lit.any():
        mean = (pixels[lit] * weights[lit, None]).sum(axis=0) / weights[lit].sum()
        peak = float(mean.max())
        scaled = mean * (255.0 / peak) if peak > 0 else mean
        color = "#%02X%02X%02XFF" % tuple(int(min(255, round(channel))) for channel in scaled)
    else:
        color = "#FFFFFFFF"
    with tempfile.TemporaryDirectory(prefix="cdmw_new_item_emi_") as temp:
        prepared = Path(temp) / f"{png.stem}_emi.png"
        luminance.save(prepared)
        produced = Path(temp) / f"{png.stem}_emi.dds"
        width, height = material_dds_size(*luminance.size, "BC4_UNORM")
        report = encode_dds_with_directxtex(
            prepared, produced, dds_format="BC4_UNORM", width=width, height=height,
            mip_count=max_mips_for_size(width, height),
            source_color_policy="ignore_srgb_metadata", on_log=on_log,
        )
        if not report or not produced.is_file() or produced.stat().st_size == 0:
            raise NewItemPlanError(f"the DDS encoder produced nothing for {png.name}")
        return produced.read_bytes(), color


def _emi_path_for(base_path: str, source_name: str) -> str:
    """An emissive output owned by its source, including sources without a template slot."""

    return _sp_path_for(base_path, source_name).removesuffix("_sp.dds") + "_emi.dds"


def encode_emissive_solid(*, on_log: Optional[Callable[[str], None]] = None) -> bytes:
    """A solid intensity map (16x16, BC4, full mips): the whole part glows.

    The game's emissive is a map times a colour times a number, so "this part glows" is a
    map that is white everywhere; the colour and the number carry the rest. A part the
    reader picked has no mask of its own to cut, and inventing one would be guessing at
    which pixels they meant.
    """

    from PIL import Image

    from cdmw.core.texture_native import encode_dds_with_directxtex
    from cdmw.domain.textures.output import max_mips_for_size

    with tempfile.TemporaryDirectory(prefix="cdmw_new_item_glow_") as temp:
        prepared = Path(temp) / "glow_emi.png"
        Image.new("L", (16, 16), 255).save(prepared)
        produced = Path(temp) / "glow_emi.dds"
        report = encode_dds_with_directxtex(
            prepared, produced, dds_format="BC4_UNORM", width=16, height=16,
            mip_count=max_mips_for_size(16, 16), source_color_policy="ignore_srgb_metadata",
            on_log=on_log,
        )
        if not report or not produced.is_file() or produced.stat().st_size == 0:
            raise NewItemPlanError("the DDS encoder produced nothing for the solid glow map")
        return produced.read_bytes()


def encode_rgb_emissive(path, *, on_log=None, stop_event=None):
    """Keep aligned DDS bytes and encode other RGB/alpha inputs without greyscaling."""
    from cdmw.core.common import raise_if_cancelled
    from cdmw.core.texture_native import encode_dds_with_directxtex, open_image_with_dds_fallback
    from cdmw.domain.textures.output import material_dds_size, max_mips_for_size
    from PIL import Image

    raise_if_cancelled(stop_event)
    path = Path(path)
    if path.suffix.casefold() == ".dds":
        from cdmw.core.dds_native import inspect_dds_native_path
        info = inspect_dds_native_path(path)
        if not info.mip_levels:
            raise NewItemPlanError(f"Invalid RGB glow DDS: {path.name}: {info.reason}")
        if material_dds_size(info.width, info.height, info.format_name) == (info.width, info.height):
            return path.read_bytes()
    with open_image_with_dds_fallback(path, slot_kind="emissive") as image:
        rgba = image.convert("RGBA")
    with tempfile.TemporaryDirectory(prefix="cdmw_rgb_glow_") as temp:
        source, output = Path(temp) / "glow.png", Path(temp) / "glow.dds"
        rgba.save(source)
        width, height = material_dds_size(*rgba.size, "BC7_UNORM")
        report = encode_dds_with_directxtex(source, output, dds_format="BC7_UNORM",
            width=width, height=height, mip_count=max_mips_for_size(width, height),
            source_color_policy="ignore_srgb_metadata", on_log=on_log, stop_event=stop_event)
        raise_if_cancelled(stop_event)
        if not report or not output.is_file():
            raise NewItemPlanError(f"The DDS encoder produced no RGB glow map for {path.name}.")
        return output.read_bytes()


def appearance_preview_part_names(part: object) -> tuple[str, ...]:
    """Native template edits target a wrapper, even when its material is shared."""
    wrapper = str(getattr(part, "cdmw_native_source_submesh_name", "") or "")
    if wrapper:
        return (wrapper,)
    return (str(getattr(part, "name", "") or ""), str(getattr(part, "material", "") or ""))


def glow_preview_parameter_groups(mesh: object, glow: object = None) -> Tuple[Dict[str, object], ...]:
    """The Glow choice as resident material parameter groups for the studio's viewport.

    The resident renderer receives the export's chosen emission and, for imported
    parts, its surface recolour. Game lighting and glass remain approximations.
    `mesh` is the ParsedMesh the preview package was built from, so group indices
    are the package's own submesh
    order. A ticked template part uses its exact PAC wrapper; imported parts match
    their material or name. It takes the reader's colour and strength; every other part goes
    back to the import's own emissive when it declares one, else its override is
    cleared outright (an explicit None, which the renderer reads as "unset").
    Every push is a complete statement over all submeshes: un-ticking needs no
    memory of what was sent before. Empty when the mesh has no submeshes.
    """

    from types import SimpleNamespace

    from cdmw.domain.textures.material_parameters import (
        evaluate_material_parameters,
        material_parameter_renderer_overrides,
        source_emissive_strength,
    )

    ticked = {str(name).casefold() for name in tuple(getattr(glow, "parts", ()) or ())}
    # floats defeat evaluate's byte-colour heuristic: (1, 1, 1) as ints would read as
    # near-black 1/255 channels
    color = tuple(float(channel) for channel in tuple(getattr(glow, "color", ()) or ())[:3])
    intensity = float(getattr(glow, "intensity", 0.0) or 0.0)
    buckets: Dict[tuple, Tuple[Dict[str, object], list]] = {}
    for index, submesh in enumerate(tuple(getattr(mesh, "submeshes", ()) or ())):
        names = {name.casefold() for name in appearance_preview_part_names(submesh)}
        wants_glow = bool(ticked & names)
        adjustment = (
            SimpleNamespace(material_role="glow", emissive_color_rgb=color, emissive_strength=intensity)
            if wants_glow
            else None
        )
        if wants_glow or source_emissive_strength(submesh) is not None:
            overrides = material_parameter_renderer_overrides(evaluate_material_parameters(
                source_slot=submesh, part_adjustment=adjustment, emissive_role=True,
            ))
            values: Dict[str, object] = {
                "emissive_intensity": overrides.get("emissive_intensity"),
                "emissive_color": overrides.get("emissive_color"),
                "emissive_color_authoritative": overrides.get("emissive_color") is not None,
            }
        else:
            values = {"emissive_intensity": None, "emissive_color": None, "emissive_color_authoritative": None}
        # Template Glow retains its layered shader's emission-only contract.
        # Imported parts also replace the underlying hue, preserving value/alpha.
        values["glow_surface_color"] = list(color) if wants_glow and not getattr(
            submesh, "cdmw_native_source_submesh_name", "") else None
        values["emission_animation"] = list(glow.animation.factors()) if wants_glow else None
        rgb = getattr(glow, "rgb", None) if wants_glow else None
        values["emission_reveal"] = list(rgb.factors()) if rgb is not None else ([0.0, 1.0, 0.0, -1.0] if wants_glow else None)
        if rgb is not None:
            values["glow_surface_color"] = None
        key = tuple((name, repr(value)) for name, value in sorted(values.items()))
        if key not in buckets:
            buckets[key] = (values, [])
        buckets[key][1].append(index)
    return tuple(
        {"source_submesh_indices": list(indices), "editor_role": "replacement_preview", **values}
        for values, indices in buckets.values()
    )


def glow_preview_mesh(mesh: object, glow: object = None) -> object:
    """Copy a preview mesh with the current Glow choice in its material authority.

    Effects builds a fresh resident package instead of sharing Model & Placement's live
    parameter channel. Put the same overrides on a copy of its input mesh so material
    synthesis carries the chosen parts, colour and strength into that package without
    changing the reusable imported source.
    """

    if glow is None or not tuple(getattr(glow, "parts", ()) or ()):
        return mesh
    updates: Dict[int, Dict[str, object]] = {}
    parameter_names = ("emissive_intensity", "emissive_color", "emissive_color_authoritative", "glow_surface_color", "emission_animation", "emission_reveal")
    for group in glow_preview_parameter_groups(mesh, glow):
        values = {name: group.get(name) for name in parameter_names}
        for index in group["source_submesh_indices"]:
            updates[int(index)] = values

    submeshes = []
    for index, source in enumerate(tuple(getattr(mesh, "submeshes", ()) or ())):
        submesh = copy.copy(source)
        overrides = getattr(source, "preview_native_material_overrides", {}) or {}
        overrides = dict(overrides) if isinstance(overrides, Mapping) else {}
        for name, value in updates[index].items():
            if value is None:
                overrides.pop(name, None)
            else:
                overrides[name] = value
        submesh.preview_native_material_overrides = overrides
        submeshes.append(submesh)

    result = copy.copy(mesh)
    result.submeshes = submeshes
    return result


NO_COLOUR_TEXTURE = ("The imported model has no colour texture. Import it with one, or turn off Plain PBR materials "
                     "on step 3 to use the template's materials.")


def _finish_plain_pbr_route(
    *,
    files: ModelFiles,
    xml_key: str,
    text: str,
    bom: bool,
    replacements: Mapping[str, PlainMaterial],
    new_files: Mapping[str, bytes],
    lines: list[str],
    warnings: list[str],
    encoded: list[str],
) -> PlainPbrRoute:
    if not replacements:
        raise NewItemPlanError(NO_COLOUR_TEXTURE)
    try:
        result = rewrite_materials(text, replacements)
    except PacXmlMaterialError as exc:
        raise NewItemPlanError(f"plain-PBR route: {exc}") from exc
    new_text = (_BOM if bom else "") + result.text
    referenced = {
        path.replace("\\", "/").casefold()
        for wrapper in find_material_wrappers(result.text)
        for path in wrapper.textures.values()
    }
    side: Dict[str, bytes] = {xml_key: new_text.encode("utf-8")}
    dropped = []
    for key, data in files.side_files.items():
        if key == xml_key:
            continue
        if key.lower().endswith(".dds") and key.replace("\\", "/").casefold() not in referenced:
            dropped.append(key)
            continue
        side[key] = data
    side.update(new_files)
    if dropped:
        lines.append(f"{len(dropped)} Builder texture(s) no wrapper names any more dropped")
    return PlainPbrRoute(
        files=ModelFiles(
            pac_data=files.pac_data,
            side_files=side,
            material_route=MaterialRoute.PLAIN_PBR.value,
            notes=tuple(lines),
            warnings=tuple(warnings),
            palette_extension=files.palette_extension,
            skeleton_edit=files.skeleton_edit,
            # Cloth paint already bound the skin rows to the template's cloth.
            cloth_painted=getattr(files, "cloth_painted", False),
            cloth_profile=getattr(files, "cloth_profile", None),
        ),
        rewritten=tuple(result.rewritten),
        lines=tuple(lines),
        warnings=tuple(warnings),
        encoded=tuple(encoded),
    )


def _plain_pbr_inputs(
    files: ModelFiles,
    sources: Mapping[str, SourceMaterialTextures],
) -> tuple:
    xml_keys = [key for key in files.side_files if key.lower().endswith(".pac_xml")]
    if len(xml_keys) != 1:
        raise NewItemPlanError(f"the import carries {len(xml_keys)} .pac_xml sidecar(s), not one")
    xml_key = xml_keys[0]
    text = files.side_files[xml_key].decode("utf-8", errors="replace")
    bom = text.startswith(_BOM)
    if bom:
        text = text[len(_BOM):]
    by_lower = {key.replace("\\", "/").casefold(): key for key in files.side_files}
    wrappers = find_material_wrappers(text)
    source_by_base: Dict[str, Optional[SourceMaterialTextures]] = {}
    for wrapper in wrappers:
        source = sources.get(wrapper.submesh_name.casefold())
        base = wrapper.textures.get("_baseColorTexture") or wrapper.textures.get("_overlayColorTexture")
        if source is not None and base:
            key = base.replace("\\", "/").casefold()
            if key not in source_by_base:
                source_by_base[key] = source
            elif source_by_base[key] != source:
                # A shared colour does not identify which finish or glow a clone owns.
                source_by_base[key] = None
    return xml_key, text, bom, by_lower, wrappers, source_by_base


def route_plain_pbr(
    files: ModelFiles,
    *,
    sources: Optional[Mapping[str, SourceMaterialTextures]] = None,
    encode: Callable[[Path], bytes] = encode_sp_from_png,
    encode_emissive: Callable[[Path], Tuple[bytes, str]] = encode_emissive_from_png,
    encode_factors: Callable[[float, float], bytes] = encode_sp_from_factors,
    encode_glow: Callable[[], bytes] = encode_emissive_solid,
    glow: object = None,
    translucency: object = None,
    on_log: Optional[Callable[[str], None]] = None,
    stop_event=None,
) -> PlainPbrRoute:
    """Rewrite import-owned wrappers to the plain shaders described by this module."""

    from cdmw.domain.cancellation import raise_if_cancelled
    raise_if_cancelled(stop_event)
    sources = dict(sources or {})
    from cdmw.services.new_item_translucency import encode_translucent_base, selected_translucency
    from cdmw.services.new_item_glow_surface import encode_glow_surface, glow_surface_regions
    from cdmw.domain.mesh.emission import GlowAnimation

    if translucency is not None:
        translucency.validate()
    translucent_matches: set[str] = set()
    surface_settings = {}
    absorption_settings = {}
    animation_settings = {}
    rgb_settings = {}
    rgb = getattr(glow, "rgb", None)
    animation = getattr(glow, "animation", GlowAnimation())
    animation.validate()
    glow_parts = {str(name).casefold() for name in tuple(getattr(glow, "parts", ()) or ())}
    glow_color = str(getattr(glow, "hex_color", lambda: "#FFFFFFFF")() or "#FFFFFFFF")
    glow_intensity = float(getattr(glow, "intensity", 1.0))
    xml_key, text, bom, by_lower, _wrappers, source_by_base = _plain_pbr_inputs(files, sources)
    from cdmw.core.material_shader_controls import edit_material_variants

    new_files: Dict[str, bytes] = {}
    emissive_done: Dict[str, Tuple[str, str]] = {}
    translucent_bases: Dict[str, str] = {}
    atlas_sp_done: Dict[str, str] = {}
    transparency_masks = {}
    lines = list(files.notes)
    warnings = list(files.warnings)
    encoded = []
    warned_sources: set[str] = set()
    all_rewritten: list[str] = []

    def route_variant(fragment: str):
        replacements: Dict[str, PlainMaterial] = {}
        for wrapper in find_material_wrappers(fragment):
            raise_if_cancelled(stop_event)
            owned = {name: path for name, path in wrapper.textures.items() if path.replace("\\", "/").casefold() in by_lower}
            if not owned:
                continue
            base = owned.get("_baseColorTexture") or owned.get("_overlayColorTexture")
            if not base:
                warnings.append(f"{wrapper.submesh_name}: the import gave it no base colour texture, so its material is left as the Builder wrote it.")
                continue
            normal = owned.get("_normalTexture", "")
            source = sources.get(wrapper.submesh_name.casefold()) or source_by_base.get(base.replace("\\", "/").casefold())
            matches = selected_translucency(translucency, wrapper.submesh_name, source)
            translucent_matches.update(matches)
            # A source transmission hint is not an explicit glass edit. Keep the
            # normal material route for every part the user has not selected.
            absorption = translucency.values_for(*matches) if matches else None
            if matches and translucency.surface_for(*matches) is not None:
                surface_settings[wrapper.submesh_name] = translucency.surface_for(*matches)
                absorption_settings[wrapper.submesh_name] = absorption
            is_atlas = source is not None and source.atlas_section is not None
            mask = translucency.mask_for(*matches) if translucency is not None and matches else None
            if mask is not None:
                if is_atlas:
                    raise NewItemPlanError("Painted transparency needs separate material textures. Import these atlas parts separately before painting.")
                transparency_masks[wrapper.submesh_name] = mask
            if is_atlas and (animation.active or rgb is not None) and glow_parts & {
                wrapper.submesh_name.casefold(), source.name.casefold(),
                str(source.atlas_section.target_submesh_name).casefold(),
                *(part.name.casefold() for part in source.atlas_sources),
            }:
                raise NewItemPlanError(f"{source.name}: animated/RGB glow requires a separate material part; split this atlas before applying it.")
            if source is not None and not is_atlas and source.normal is None:
                normal = ""
            source_name = source.name if source is not None else wrapper.submesh_name
            if absorption is not None and source is not None:
                # A base can be shared with an opaque part. Give the glass its own
                # source-derived encode; transcoding the Builder's BC1 cannot restore
                # the colour precision that absorption amplifies into visible noise.
                precise_base = _sp_path_for(base, source.name).removesuffix("_sp.dds") + "_translucent_base.dds"
                if precise_base not in translucent_bases:
                    data = encode_translucent_base(source, on_log=on_log, stop_event=stop_event)
                    translucent_bases[precise_base] = precise_base if data is not None else base
                    if data is not None:
                        new_files[precise_base] = data
                        encoded.append(precise_base)
                base = translucent_bases[precise_base]
            if source is not None and source.name not in warned_sources:
                warned_sources.add(source.name)
                if source.alpha_mode in {"BLEND", "MASK"} and absorption is None:
                    detail = f" (cutoff {source.alpha_cutoff:g})" if source.alpha_mode == "MASK" else ""
                    warnings.append(
                        f"{source.name}: source {source.alpha_mode}{detail} opacity is retained in the base DDS, "
                        "but the plain-PBR game shader has no verified mapping for this alpha mode; "
                        "the exported material does not support the source transparency behavior."
                    )
                if source.double_sided and absorption is None:
                    warnings.append(f"{source.name}: the source is double-sided; the plain-PBR export has no verified two-sided game shader mapping.")
            material = ""
            how = ""
            if is_atlas:
                sp_path = _sp_path_for(base, source.name)
                sp_key = sp_path.casefold()
                if sp_key in atlas_sp_done:
                    material = atlas_sp_done[sp_key]
                    how = "_sp from source atlas PBR maps/factors"
                else:
                    atlas_sp_data = _encode_atlas_sp(source, encode)
                    if atlas_sp_data is not None:
                        if sp_key not in {k.casefold() for k in new_files}:
                            new_files[sp_path] = atlas_sp_data
                            encoded.append(sp_path)
                        atlas_sp_done[sp_key] = sp_path
                        material = sp_path
                        how = "_sp from source atlas PBR maps/factors"
                    else:
                        material = owned.get("_detailMaskTexture", "")
                        how = "_sp from the Builder's baked material atlas"
                        if material:
                            warnings.append(
                                f"{wrapper.submesh_name}: no raw atlas PBR sources were available, "
                                "so the Builder's baked atlas stands in as _sp (matte-clamped)."
                            )
            elif source is not None and any(path is not None for path in (source.material, source.roughness, source.metallic)):
                source_map_names = ", ".join(path.name for path in (source.material, source.roughness, source.metallic) if path is not None)
                sp_path = _sp_path_for(base, source.name)
                if sp_path.casefold() not in {k.casefold() for k in new_files}:
                    if on_log:
                        on_log(f"Encoding {source_map_names} -> {sp_path.rsplit('/', 1)[-1]} (BC1, G roughness, B metalness)")
                    new_files[sp_path] = _encode_source_sp(source, encode)
                    encoded.append(sp_path)
                material = sp_path
                how = f"_sp from {source_map_names}"
            elif source is not None:
                # a source with factors and no map: a solid _sp says what the factors say
                sp_path = _sp_path_for(base, source.name)
                if sp_path.casefold() not in {k.casefold() for k in new_files}:
                    if on_log:
                        on_log(f"Encoding a solid _sp for {source.name} (roughness {source.roughness_factor:g}, metalness {source.metallic_factor:g}) -> {sp_path.rsplit('/', 1)[-1]}")
                    new_files[sp_path] = encode_factors(source.roughness_factor, source.metallic_factor)
                    encoded.append(sp_path)
                material = sp_path
                how = f"_sp from the source's factors (roughness {source.roughness_factor:g}, metalness {source.metallic_factor:g})"
            elif owned.get("_detailMaskTexture"):
                material = owned["_detailMaskTexture"]
                how = "_sp from the Builder's material mask (its roughness clamped towards matte)"
                warnings.append(f"{wrapper.submesh_name}: no source metallic/roughness map is known, so the Builder's mask stands in as _sp; its roughness was clamped towards matte.")
            else:
                how = "no _sp (the shader's default roughness and metalness)"
            emissive = owned.get("_emissiveIntensityTexture", "")
            color = wrapper.value("_emissiveColor") or "#FFFFFFFF"
            try:
                intensity = float(wrapper.value("_emissiveIntensity") or 1.0)
            except ValueError:
                intensity = 1.0
            # by the source material the reader picked, or by the wrapper name a caller used
            wants_glow = wrapper.submesh_name.casefold() in glow_parts or (
                source is not None and str(source.name or "").casefold() in glow_parts
            )
            if wants_glow and (animation.active or rgb is not None):
                animation_settings[wrapper.submesh_name] = animation
            if wants_glow and rgb is not None:
                if source is None or source.emissive is None:
                    raise NewItemPlanError(f"{source_name}: RGB glow needs a source glow texture.")
                rgb_settings[wrapper.submesh_name] = (rgb, glow_color)
            factor_glow = (
                source is not None and source.emissive is None
                and bool(source.emissive_color) and source.emissive_color[:7] != "#000000" and source.emissive_intensity > 0.0
            )
            if is_atlas:
                baked = _encode_atlas_emissive(source, encode_emissive, glow)
                if baked is None:
                    emissive, color, intensity = "", "#FFFFFFFF", 0.0
                else:
                    data, color, intensity = baked
                    emissive = _emi_path_for(base, source_name)
                    new_files[emissive] = data
                    encoded.append(emissive)
            elif factor_glow and not wants_glow:
                # the model's own glow, stated as a factor rather than a map: a solid map is
                # what "this whole material glows" means, and the colour and strength are the
                # source's own
                emissive = _emi_path_for(base, source_name)
                key = emissive.replace("\\", "/").casefold()
                if key not in emissive_done:
                    if on_log:
                        on_log(f"Encoding a solid glow map for {source.name} -> {emissive.rsplit('/', 1)[-1]} "
                               f"(BC4, {source.emissive_color} x{source.emissive_intensity:g} from the source's emissive factor)")
                    new_files[emissive] = encode_glow()
                    encoded.append(emissive)
                    emissive_done[key] = (emissive, source.emissive_color)
                emissive = emissive_done[key][0]
                color, intensity = source.emissive_color, source.emissive_intensity
            elif wants_glow and (source is None or source.emissive is None):
                # the reader asked for this part: a solid map, their colour, their strength
                emissive = _emi_path_for(base, source_name)
                key = emissive.replace("\\", "/").casefold()
                if key not in emissive_done:
                    if on_log:
                        on_log(f"Encoding a solid glow map for {wrapper.submesh_name} -> {emissive.rsplit('/', 1)[-1]} (BC4)")
                    new_files[emissive] = encode_glow()
                    encoded.append(emissive)
                    emissive_done[key] = (emissive, glow_color)
                emissive = emissive_done[key][0]
                color, intensity = glow_color, glow_intensity
            elif emissive and (source is None or source.emissive is None):
                # The template's material glows and the import brought nothing to glow with.
                # The map the Builder generates for that slot is a flat mid-grey -- "glow at
                # half strength everywhere" -- and the template's own intensity is up at 10 on
                # a magic sword, so an imported blade came out lit like a torch, its albedo
                # washed out under the colour the template glowed in. A model that did not ask
                # to glow does not glow: dropping the binding takes the shader back to
                # SkinnedMeshStandard and the flat map out of the payload with it.
                warnings.append(
                    f"{wrapper.submesh_name}: the template's material glows and your model brought no emissive map, "
                    "so the glow is off. Choose the parts that glow on the Model step if you want it."
                )
                emissive, color, intensity = "", "#FFFFFFFF", 1.0
            elif source is not None and source.emissive is not None:
                emissive = _emi_path_for(base, source_name)
                if wants_glow and rgb is not None:
                    emissive = emissive.removesuffix(".dds") + "_rgb.dds"
                key = emissive.replace("\\", "/").casefold()
                if key not in emissive_done:
                    if on_log:
                        format_note = "RGB and alpha retained" if wants_glow and rgb is not None else "BC4 intensity, colour from the source"
                        on_log(f"Encoding {source.emissive.name} -> {emissive.rsplit('/', 1)[-1]} ({format_note})")
                    data, color = ((encode_rgb_emissive(source.emissive, on_log=on_log, stop_event=stop_event), glow_color)
                                   if wants_glow and rgb is not None else _encode_source_emissive(source, encode_emissive))
                    new_files[emissive] = data
                    encoded.append(emissive)
                    emissive_done[key] = (emissive, color)
                emissive, color = emissive_done[key]
                intensity = source.emissive_intensity
                if wants_glow:
                    # the source glows and the reader also said how: the map is the source's,
                    # the colour and the strength are theirs
                    color, intensity = glow_color, glow_intensity
            regions = () if wants_glow and rgb is not None else glow_surface_regions(source, wrapper.submesh_name, glow_parts)
            if regions:
                payload = new_files.get(base)
                if payload is None:
                    payload = files.side_files[by_lower[base.replace("\\", "/").casefold()]]
                identity = hashlib.sha256(payload + glow_color.encode() + repr(regions).encode()).hexdigest()[:16]
                coloured_base = base.removesuffix(".dds") + f"_glow_{identity}.dds"
                if coloured_base not in new_files:
                    new_files[coloured_base] = encode_glow_surface(payload, glow_color, regions,
                        part_name=wrapper.submesh_name, stop_event=stop_event)
                    encoded.append(coloured_base)
                base = coloured_base
            if absorption is not None and emissive:
                warnings.append(
                    f"{source_name}: translucent emission keeps the emissive map, colour and strength, "
                    "but the game's translucent shader does not draw glow."
                )
            replacements[wrapper.submesh_name] = PlainMaterial(
                base=base, normal=normal, material=material,
                emissive_texture=emissive, emissive_color=color, emissive_intensity=intensity,
                translucency=absorption,
            )
            parts = ["base", "normal" if normal else "no normal", how]
            if emissive:
                parts.append(f"emissive {color} x{intensity:g}")
            lines.append(f"{wrapper.submesh_name}: {replacements[wrapper.submesh_name].shader}, " + ", ".join(parts))
        if not replacements:
            return fragment, ()
        try:
            res = rewrite_materials(fragment, replacements)
        except PacXmlMaterialError as exc:
            raise NewItemPlanError(f"plain-PBR route: {exc}") from exc
        all_rewritten.extend(res.rewritten)
        return res.text, res.rewritten

    text, _variant_rewrites = edit_material_variants(text, route_variant)
    if not all_rewritten:
        raise NewItemPlanError(NO_COLOUR_TEXTURE)
    if translucency is not None:
        missing = {name.casefold() for name in translucency.parts} - translucent_matches
        if missing:
            raise NewItemPlanError("Translucency materials were not found in the exported model: " + ", ".join(sorted(missing)))
        warnings.append(
            "Experimental SkinnedMeshTranslucent: thickness and extinction control absorption. "
            "Viewport transmission is approximate; game refraction and lighting may differ."
        )
    new_text = (_BOM if bom else "") + text
    referenced = {
        path.replace("\\", "/").casefold()
        for wrapper in find_material_wrappers(text)
        for path in wrapper.textures.values()
    }
    side: Dict[str, bytes] = {xml_key: new_text.encode("utf-8")}
    dropped = []
    for key, data in files.side_files.items():
        if key == xml_key:
            continue
        if key.lower().endswith(".dds") and key.replace("\\", "/").casefold() not in referenced:
            dropped.append(key)
            continue
        side[key] = data
    side.update(new_files)
    if dropped:
        lines.append(f"{len(dropped)} Builder texture(s) no wrapper names any more dropped")
    result = PlainPbrRoute(
        files=ModelFiles(
            pac_data=files.pac_data,
            side_files=side,
            material_route=MaterialRoute.PLAIN_PBR.value,
            notes=tuple(lines),
            warnings=tuple(warnings),
            palette_extension=files.palette_extension,
            skeleton_edit=files.skeleton_edit,
            # Cloth paint already bound the skin rows to the template's cloth.
            cloth_painted=getattr(files, "cloth_painted", False),
            cloth_profile=getattr(files, "cloth_profile", None),
        ),
        rewritten=tuple(dict.fromkeys(all_rewritten)),
        lines=tuple(lines),
        warnings=tuple(warnings),
        encoded=tuple(encoded),
    )
    if animation_settings:
        from cdmw.core.pac_xml_emission import rewrite_emission_animation
        side = dict(result.files.side_files)
        rewritten_text = rewrite_emission_animation(side[xml_key].decode("utf-8-sig"), animation_settings)
        side[xml_key] = ((_BOM if bom else "") + rewritten_text).encode("utf-8")
        result = replace(result, files=replace(result.files, side_files=side))
    if rgb_settings:
        from cdmw.core.pac_xml_emission import rewrite_rgb_emission
        side = dict(result.files.side_files)
        rewritten_text = rewrite_rgb_emission(side[xml_key].decode("utf-8-sig"), rgb_settings)
        side[xml_key] = ((_BOM if bom else "") + rewritten_text).encode("utf-8")
        result = replace(result, files=replace(result.files, side_files=side))
    if surface_settings:
        from cdmw.services.translucency_surface import apply_translucency_surface

        side = dict(result.files.side_files)
        sources = {key.replace("\\", "/").casefold(): data for key, data in side.items()}
        try:
            text, generated = apply_translucency_surface(side[xml_key].decode("utf-8-sig"),
                absorption_settings, surface_settings, xml_key.removesuffix("_xml"),
                lambda path: sources.get(path.replace("\\", "/").casefold()), stop_event=stop_event)
        except ValueError as exc:
            raise NewItemPlanError(str(exc)) from exc
        side.update(generated)
        side[xml_key] = ((_BOM if bom else "") + text).encode("utf-8")
        result = replace(result, files=replace(result.files, side_files=side))
    if transparency_masks:
        from cdmw.services.transparency_masks import apply_translucency_masks
        side = dict(result.files.side_files)
        sources = {key.replace("\\", "/").casefold(): data for key, data in side.items()}
        text, generated = apply_translucency_masks(side[xml_key].decode("utf-8-sig"), transparency_masks,
            xml_key, lambda path: sources.get(path.replace("\\", "/").casefold()),
            stop_event=stop_event, on_log=on_log)
        side.update(generated)
        side[xml_key] = (b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8")
        result = replace(result, files=replace(result.files, side_files=side))
    return result


def route_model_files(
    files: ModelFiles,
    route: MaterialRoute,
    *,
    result: object = None,
    scene: object = None,
    glow: object = None,
    translucency: object = None,
    on_log: Optional[Callable[[str], None]] = None,
    stop_event=None,
) -> ModelFiles:
    """`files` written the way `route` says: the Builder's as they are, or the plain-PBR
    rewrite with the source textures found through `result` and `scene` when given, and
    the parts `glow` names lit in its colour."""

    if route is MaterialRoute.PLAIN_PBR:
        sources = source_materials_from_import(result, scene) if result is not None and scene is not None else {}
        return route_plain_pbr(files, sources=sources, glow=glow, translucency=translucency,
                               on_log=on_log, stop_event=stop_event).files
    if translucency is not None:
        raise NewItemPlanError("Enable Plain PBR materials to export translucency.")
    if getattr(getattr(glow, "animation", None), "active", False) or getattr(glow, "rgb", None) is not None:
        raise NewItemPlanError("Enable Plain PBR materials to export animated or RGB glow.")
    return ModelFiles(
        pac_data=files.pac_data, side_files=files.side_files, material_route=MaterialRoute.BUILDER.value,
        notes=(*files.notes, "the Builder's material sidecar as it came (Material Authority)"), warnings=files.warnings,
        palette_extension=files.palette_extension, skeleton_edit=files.skeleton_edit,
        cloth_painted=getattr(files, "cloth_painted", False),
        cloth_profile=getattr(files, "cloth_profile", None),
    )


__all__ = [
    "PlainPbrRoute",
    "encode_emissive_solid",
    "SourceMaterialTextures",
    "encode_emissive_from_png",
    "encode_sp_from_factors",
    "encode_sp_from_png",
    "route_model_files",
    "route_plain_pbr",
    "source_materials_from_import",
]
