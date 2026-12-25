"""Reads the pictures PBR Studio opens, and writes a plain uncompressed DDS."""

from __future__ import annotations

import logging
import struct
from pathlib import Path, PurePosixPath
from typing import Dict, Optional

import numpy as np
from PIL import Image

from cdmw.domain.textures.editor_composite import _resize_rgba_premultiplied

_logger = logging.getLogger(__name__)

_MAP_SUFFIXES = (("normal", "_n"), ("material", "_sp"))
_DDS_MAGIC = b"DDS "
_DDSD_REQUIRED = 0x1 | 0x2 | 0x4 | 0x1000 | 0x8  # CAPS|HEIGHT|WIDTH|PIXELFORMAT|PITCH
_DDPF_FOURCC = 0x4
_DDPF_RGB = 0x40
_DDPF_ALPHAPIXELS = 0x1
_DDSCAPS_TEXTURE = 0x1000
_DXGI_R8G8B8A8_UNORM = 28
_DXGI_R8G8B8A8_UNORM_SRGB = 29


def _decode_uncompressed_rgba8_dds(path: Path) -> Optional[np.ndarray]:
    """Decode uncompressed RGBA8 DX9 or DX10 DDS payloads without external tools."""
    data = path.read_bytes()
    if len(data) < 128 or data[:4] != _DDS_MAGIC:
        return None
    header_size, flags, height, width = struct.unpack_from("<4I", data, 4)
    if header_size != 124 or width <= 0 or height <= 0:
        return None
    pf_size, pf_flags, pf_fourcc, pf_bpp, r_mask, g_mask, b_mask, a_mask = struct.unpack_from(
        "<2I4s5I", data, 76
    )
    if pf_size != 32:
        return None
    payload_offset = 128
    if (pf_flags & _DDPF_FOURCC) and pf_fourcc == b"DX10":
        if len(data) < 148:
            return None
        dxgi_format, dim = struct.unpack_from("<2I", data, 128)
        if dim != 3 or dxgi_format not in (_DXGI_R8G8B8A8_UNORM, _DXGI_R8G8B8A8_UNORM_SRGB):
            return None
        payload_offset = 148
    elif pf_flags & _DDPF_RGB and pf_bpp == 32:
        if (r_mask, g_mask, b_mask, a_mask) != (0x000000FF, 0x0000FF00, 0x00FF0000, 0xFF000000):
            return None
    else:
        return None
    needed = width * height * 4
    if len(data) < payload_offset + needed:
        return None
    arr = np.frombuffer(data, dtype=np.uint8, count=needed, offset=payload_offset)
    return arr.reshape((height, width, 4)).copy()


def load_image_rgba8(path: Path | str) -> np.ndarray:
    """Load PNG/TGA/BMP/JPG or DDS into an (H, W, 4) uint8 RGBA array at native resolution."""
    src = Path(path).expanduser().resolve()
    if src.suffix.lower() == ".dds":
        uncompressed = _decode_uncompressed_rgba8_dds(src)
        if uncompressed is not None:
            return uncompressed
        try:
            from cdmw.core.texture_native_rgba import decode_dds_rgba8_with_directxtex

            arr = decode_dds_rgba8_with_directxtex(src)
            if arr is not None:
                return np.asarray(arr, dtype=np.uint8).copy()
        except Exception:
            pass
        try:
            from cdmw.core.texture_native import ensure_native_dds_preview_png

            png_path = ensure_native_dds_preview_png(src, max_dimension=0)
            if png_path is not None and Path(png_path).is_file():
                with Image.open(png_path) as img:
                    return np.asarray(img.convert("RGBA"), dtype=np.uint8).copy()
        except Exception as exc:
            raise ValueError(f"Failed to decode DDS '{src.name}': {exc}") from exc
        raise ValueError(f"Unsupported or unreadable DDS file '{src.name}'.")
    with Image.open(src) as img:
        return np.asarray(img.convert("RGBA"), dtype=np.uint8).copy()


def write_rgba8_dds(
    path: Path | str,
    rgba: np.ndarray,
    *,
    srgb: bool = False,
    alpha_mode: int = 1,
) -> None:
    """Write a standard DX10 uncompressed R8G8B8A8 DDS texture."""
    arr = np.ascontiguousarray(rgba, dtype=np.uint8)
    if arr.ndim != 3 or arr.shape[2] != 4:
        raise ValueError(f"Expected (H, W, 4) uint8 array for DDS export, got {arr.shape}")
    height, width = int(arr.shape[0]), int(arr.shape[1])
    pitch = width * 4
    header = bytearray(128)
    header[:4] = _DDS_MAGIC
    struct.pack_into("<7I", header, 4, 124, _DDSD_REQUIRED, height, width, pitch, 1, 1)
    # DDS_PIXELFORMAT at offset 76: dwSize=32, dwFlags=DDPF_FOURCC, dwFourCC="DX10"
    struct.pack_into("<2I4s5I", header, 76, 32, _DDPF_FOURCC, b"DX10", 0, 0, 0, 0, 0)
    struct.pack_into("<I", header, 108, _DDSCAPS_TEXTURE)
    dx10 = struct.pack(
        "<5I",
        _DXGI_R8G8B8A8_UNORM_SRGB if srgb else _DXGI_R8G8B8A8_UNORM,
        3,  # D3D10_RESOURCE_DIMENSION_TEXTURE2D
        0,
        1,
        int(alpha_mode) if srgb else 0,
    )
    out_path = Path(path).expanduser().resolve()
    from cdmw.core.protected_roots import check_writable

    check_writable(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(bytes(header) + dx10 + arr.tobytes())


def companion_maps(base_color: Path) -> Dict[str, Path]:
    """The normal and material maps beside a base color, by the names the game gives them."""
    found = {}
    for role, suffix in _MAP_SUFFIXES:
        candidate = base_color.with_name(f"{base_color.stem}{suffix}{base_color.suffix}")
        if candidate.is_file():
            found[role] = candidate
    return found


def game_companion_maps(archives, game_path: str, found: Dict[str, Path], *, stop_event=None) -> Dict[str, Path]:
    """The normal and material maps the game has for a base color, for the ones ``found`` lacks.

    A texture opened from the archives lies alone in the preview folder, so its maps are taken
    from the archives too. ``archives`` is the loaded catalogue; call this on a worker thread.
    """
    path = PurePosixPath(str(game_path or "").replace("\\", "/"))
    if archives is None or not path.name:
        return {}
    from cdmw.services.archive_preview_service import ensure_archive_preview_source
    from cdmw.services.dmm_runtime_mount import entry_as_served

    maps = {}
    try:
        index = archives.open(stop_event)
        for role, suffix in _MAP_SUFFIXES:
            entry = None if role in found else index.active_entry(str(path.with_name(f"{path.stem}{suffix}.dds")))
            if entry is not None:
                maps[role] = Path(ensure_archive_preview_source(entry_as_served(archives.package_root, entry))[0])
    except (OSError, ValueError) as exc:  # the picked texture still opens; the page says which maps it has
        _logger.warning("Could not look up the maps of %s in the archives: %s", path.name, exc)
    return maps


def match_size_rgba(rgba: np.ndarray, width: int, height: int, *, straight_alpha: bool = False) -> np.ndarray:
    """Resize a map. ``straight_alpha`` is for maps whose alpha is one more data channel."""
    if rgba.shape[1] == width and rgba.shape[0] == height:
        return rgba
    interpolation = "area" if (width < rgba.shape[1] or height < rgba.shape[0]) else "linear"
    if not straight_alpha:
        return _resize_rgba_premultiplied(rgba, width, height, interpolation)
    opaque = rgba.copy()
    opaque[..., 3] = 255
    out = _resize_rgba_premultiplied(opaque, width, height, interpolation).copy()
    alpha = np.repeat(rgba[..., 3:4], 4, axis=2)
    alpha[..., 3] = 255
    out[..., 3] = _resize_rgba_premultiplied(alpha, width, height, interpolation)[..., 0]
    return out
