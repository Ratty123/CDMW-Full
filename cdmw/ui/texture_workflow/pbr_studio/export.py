"""Writes a PBR Studio texture set as PNG and DDS files."""

from __future__ import annotations

import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image

from cdmw.domain.textures.output import material_dds_size, max_mips_for_size
from cdmw.domain.textures.texture_set import (
    TextureSetDocument,
    composite_texture_set,
    layer_paints_channel,
    pack_texture_set_to_maps,
)
from cdmw.domain.textures.uv_wireframe_and_dilation import dilate_uv_seams, rasterize_uv_coverage_mask
from cdmw.ui.texture_workflow.pbr_studio.image_files import match_size_rgba, write_rgba8_dds

#: Format, color policy and mip alpha policy of a map that was not opened from a game texture.
_NEW_MAP_DDS_SPECS: Dict[str, Tuple[str, str, str]] = {
    "albedo": ("BC7_UNORM_SRGB", "assume_srgb", "default"),
    "material": ("BC7_UNORM", "ignore_srgb_metadata", "separate"),
    "normal": ("BC5_UNORM", "ignore_srgb_metadata", "separate"),
    "ao": ("BC4_UNORM", "ignore_srgb_metadata", "separate"),
    "height": ("BC4_UNORM", "ignore_srgb_metadata", "separate"),
    "opacity": ("BC4_UNORM", "ignore_srgb_metadata", "separate"),
    "layer_mask": ("BC4_UNORM", "ignore_srgb_metadata", "separate"),
    "emissive": ("BC7_UNORM_SRGB", "assume_srgb", "default"),
}
_ROLE_SUFFIXES = {
    "albedo": "_albedo",
    "material": "_materialTexture",
    "normal": "_normal",
    "ao": "_ao",
    "height": "_height",
    "emissive": "_emissive",
    "opacity": "_opacity",
    "layer_mask": "_layerMask",
}
#: How the game names the maps beside a base color such as ``cd_phm_00_vest_0083.dds``.
_GAME_ROLE_SUFFIXES = {"material": "_sp", "normal": "_n", "emissive": "_emi", "height": "_disp"}
_ROLE_CHANNELS = {
    "albedo": ("base_color", "opacity"),
    "material": ("roughness", "metalness"),
    "layer_mask": ("layer_mask",),
}


@dataclass(frozen=True, slots=True)
class _PlannedMap:
    role: str
    stem: str
    #: The .dds file the map was opened from; the written file gets its name, format and size.
    original: Optional[Path]
    edited: bool


def _painted(doc: TextureSetDocument, role: str) -> bool:
    return any(
        layer_paints_channel(layer, channel)
        for layer in doc.layers for channel in _ROLE_CHANNELS.get(role, (role,))
    )


def _plan_maps(doc: TextureSetDocument, stem: str) -> List[_PlannedMap]:
    """The maps to write: every opened one, and any other that a visible layer paints on."""
    originals = {
        role: path for role, path in doc.source_paths.items()
        if role in doc.source_maps and path.suffix.lower() == ".dds" and path.is_file()
    }
    base = originals.get("albedo")
    clean_stem = str(stem or "").strip() or "pbr_studio"
    planned: List[_PlannedMap] = []
    names: set[str] = set()
    for role, suffix in _ROLE_SUFFIXES.items():
        painted = _painted(doc, role)
        if role not in doc.source_maps and not painted and not (role in doc.base_channels and role not in ("opacity",)):
            continue
        if role == "opacity" and "opacity" not in doc.source_maps and "albedo" in doc.source_maps:
            continue  # Written as the alpha of the base color.
        original = originals.get(role)
        if original is not None and original.stem.lower() not in names:
            name = original.stem
        elif base is not None and role in _GAME_ROLE_SUFFIXES:
            name = f"{base.stem}{_GAME_ROLE_SUFFIXES[role]}"
        else:
            name = f"{base.stem if base is not None else clean_stem}{suffix}"
        names.add(name.lower())
        planned.append(_PlannedMap(role, name, original, painted))
    return planned


def planned_export_files(
    doc: TextureSetDocument, out_dir: Path | str, stem: str, *, export_dds: bool = True, export_png: bool = True
) -> List[Path]:
    """The files `export_packed_pbr_set` writes, so that the page can ask before it replaces any."""
    folder = Path(out_dir).expanduser().resolve()
    suffixes = [suffix for suffix, wanted in ((".png", export_png), (".dds", export_dds)) if wanted]
    return [folder / f"{item.stem}{suffix}" for item in _plan_maps(doc, stem) for suffix in suffixes]


def _write_like_original(rgba: np.ndarray, original: Path, target: Path) -> None:
    from cdmw.core.texture_pipeline.inspection import parse_dds
    from cdmw.domain.textures.original_output import original_texture_output
    from cdmw.services.texture_editor_service import TextureEditorNativeDdsService

    output = original_texture_output(parse_dds(original), width=rgba.shape[1], height=rgba.shape[0])
    TextureEditorNativeDdsService().export_rgba_matching_original(rgba, output, target)


def _write_new_map(role: str, rgba: np.ndarray, png: Path, target: Path, *, compressed: bool) -> None:
    from cdmw.core.texture_native import encode_dds_with_directxtex, find_directxtex_texture_binary

    if not compressed or find_directxtex_texture_binary() is None:
        write_rgba8_dds(target, rgba, srgb=(role in {"albedo", "emissive"}))
        return
    dds_format, color_policy, alpha_policy = _NEW_MAP_DDS_SPECS[role]
    width, height = material_dds_size(rgba.shape[1], rgba.shape[0], dds_format)
    report = encode_dds_with_directxtex(
        png,
        target,
        dds_format=dds_format,
        width=width,
        height=height,
        mip_count=max_mips_for_size(width, height),
        overwrite=True,
        source_color_policy=color_policy,
        mip_alpha_policy=alpha_policy,
    )
    if not report or not target.is_file():
        raise RuntimeError(f"Native DirectXTex DDS encode failed for '{role}'.")


def _composite_for_export(doc: TextureSetDocument, uvs, faces, dilation_px: int) -> Dict[str, np.ndarray]:
    composited = composite_texture_set(doc)
    steps = max(0, int(dilation_px))
    coverage: Optional[np.ndarray] = None
    if steps > 0 and uvs and faces:
        candidate = rasterize_uv_coverage_mask(
            doc.width, doc.height, np.asarray(uvs, dtype=np.float32), np.asarray(faces, dtype=np.int64).reshape(-1)
        )
        if np.any(candidate):
            coverage = candidate
            for channel, pixels in list(composited.items()):
                composited[channel] = dilate_uv_seams(
                    pixels,
                    coverage,
                    radius=steps,
                    preserve_alpha=(channel == "base_color"),
                    renormalize_normal=(channel == "normal"),
                )
    return pack_texture_set_to_maps(doc, composited, coverage_mask=coverage, dilation_px=steps)


def export_packed_pbr_set(
    doc: TextureSetDocument,
    out_dir: Path | str,
    stem: str,
    *,
    uvs: Sequence[Tuple[float, float]] = (),
    faces: Sequence[Tuple[int, int, int]] = (),
    dilation_px: int = 0,
    export_dds: bool = True,
    export_png: bool = True,
    compressed: bool = True,
) -> Dict[str, Path]:
    """Flatten the layers, extend the colors past the UV seams, and write each map.

    A map opened from a .dds file is written under the same name, in the same format and
    size, so that it can take that texture's place in a mod. When no layer changes such a
    map, its file is copied, because writing it again would only lose quality.
    """
    from cdmw.core.protected_roots import check_writable

    target_dir = Path(out_dir).expanduser().resolve()
    check_writable(target_dir)
    planned = _plan_maps(doc, stem)
    for path in planned_export_files(doc, target_dir, stem, export_dds=export_dds, export_png=export_png):
        check_writable(path)
    packed = _composite_for_export(doc, uvs, faces, dilation_px)
    target_dir.mkdir(parents=True, exist_ok=True)
    written: Dict[str, Path] = {}
    with tempfile.TemporaryDirectory(prefix="cdmw-pbr-export-") as temp_dir:
        for item in planned:
            pixels = packed.get(item.role)
            if pixels is None:
                continue
            rgba = pixels if pixels.ndim == 3 else np.dstack([pixels, pixels, pixels, np.full_like(pixels, 255)])
            if item.original is not None:
                rgba = _at_original_size(doc, item, rgba)
            png = (target_dir if export_png else Path(temp_dir)) / f"{item.stem}.png"
            Image.fromarray(np.ascontiguousarray(rgba)).save(png)
            if export_png:
                written[f"{item.role}_png"] = png
            if not export_dds:
                continue
            target = target_dir / f"{item.stem}.dds"
            if item.original is None:
                _write_new_map(item.role, rgba, png, target, compressed=compressed)
            elif item.edited:
                _write_like_original(rgba, item.original, target)
            elif item.original.resolve() != target:
                shutil.copyfile(item.original, target)
            written[f"{item.role}_dds"] = target
    return written


def _at_original_size(doc: TextureSetDocument, item: _PlannedMap, rgba: np.ndarray) -> np.ndarray:
    """The maps of one game texture often differ in size; the set is painted at the largest."""
    from cdmw.core.texture_pipeline.inspection import parse_dds

    info = parse_dds(item.original)
    width, height = int(info.width), int(info.height)
    if not item.edited:
        rgba = doc.source_maps[item.role]
    return match_size_rgba(rgba, width, height, straight_alpha=item.role != "albedo")


__all__ = ["export_packed_pbr_set", "planned_export_files"]
