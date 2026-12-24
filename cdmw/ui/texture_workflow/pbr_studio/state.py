"""Headless document state, DDS/PNG/Mesh I/O, brush stamping, and export for PBR Studio."""

from __future__ import annotations

import tempfile
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple
from uuid import uuid4

import numpy as np
from PIL import Image

from cdmw.domain.textures.editor_composite import _resize_rgba_premultiplied
from cdmw.domain.textures.output import max_mips_for_size

from cdmw.domain.textures.texture_set import (
    PBR_CHANNELS,
    SCALAR_CHANNELS,
    SUPPORTED_BLEND_MODES,
    TextureSetDocument,
    TextureSetLayer,
    composite_texture_set,
    pack_texture_set_to_maps,
    unpack_packed_maps_to_texture_set,
)
from cdmw.domain.textures.uv_wireframe_and_dilation import (
    UvOverlapResult,
    blend_uv_overlap_tint,
    compute_uv_overlap,
    dilate_uv_seams,
    rasterize_uv_coverage_mask,
    rasterize_uv_wireframe,
)

#: (width, height, UV layout revision): which layout an overlap result belongs to.
UvOverlapKey = Tuple[int, int, int]


def compute_layout_overlap(
    width: int, height: int, uvs: Sequence[Tuple[float, float]], faces: Sequence[Tuple[int, int, int]]
) -> Optional[UvOverlapResult]:
    """The overlap of one UV layout; pure, so it can run on a worker thread."""
    if not uvs or not faces:
        return None
    return compute_uv_overlap(
        width, height, np.asarray(uvs, dtype=np.float32), np.asarray(faces, dtype=np.int64)
    )


def overlap_warning_text(result: Optional[UvOverlapResult]) -> str:
    """What PBR Studio says before painting when the UV layout shares texels ("" when not)."""
    if result is None or not result.has_overlap:
        return ""
    percent = result.overlap_fraction * 100.0
    mirrored = (f" ({result.mirrored_texels} by a mirrored island)" if result.mirrored_texels else "")
    return (f"Warning: {percent:.1f}% of the texels are shared by overlapping UVs{mirrored}. "
            "A stroke there paints every surface that uses them.")

PBR_STUDIO_CHANNELS: Tuple[Tuple[str, str], ...] = (
    ("pbr_preview", "PBR Preview"),
    ("base_color", "Base Color"),
    ("roughness", "Roughness"),
    ("metalness", "Metalness"),
    ("normal", "Normal"),
    ("ao", "AO"),
    ("height", "Height"),
)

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


def load_mesh_uvs(path: Path | str) -> Tuple[List[Tuple[float, float]], List[Tuple[int, int, int]]]:
    """Load UV coordinates and triangle indices from an OBJ or game PAC/PAM/PAMLOD file."""
    src = Path(path).expanduser().resolve()
    if src.suffix.lower() == ".obj":
        return _parse_obj_uvs(src)
    from cdmw.services.mesh_service import MeshService

    mesh = MeshService().load_mesh_file(src, run_roundtrip=False)
    submeshes = mesh.lod_levels[0] if getattr(mesh, "lod_levels", None) else mesh.submeshes
    uvs: List[Tuple[float, float]] = []
    faces: List[Tuple[int, int, int]] = []
    for sub in submeshes:
        sub_uvs = getattr(sub, "uvs", None) or []
        sub_faces = getattr(sub, "faces", None) or []
        if not sub_uvs or not sub_faces:
            continue
        base = len(uvs)
        uvs.extend((float(u), float(v)) for u, v in sub_uvs)
        for i0, i1, i2 in sub_faces:
            faces.append((base + int(i0), base + int(i1), base + int(i2)))
    if not uvs or not faces:
        raise ValueError(f"No UV triangles found in '{src.name}'.")
    return uvs, faces


def _parse_obj_uvs(path: Path) -> Tuple[List[Tuple[float, float]], List[Tuple[int, int, int]]]:
    raw_vt: List[Tuple[float, float]] = []
    out_uvs: List[Tuple[float, float]] = []
    faces: List[Tuple[int, int, int]] = []
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        parts = line.strip().split()
        if not parts:
            continue
        if parts[0] == "vt" and len(parts) >= 3:
            raw_vt.append((float(parts[1]), float(parts[2])))
        elif parts[0] == "f" and len(parts) >= 4:
            poly: List[int] = []
            for tok in parts[1:]:
                comps = tok.split("/")
                if len(comps) >= 2 and comps[1]:
                    vt_idx = int(comps[1])
                    resolved = vt_idx - 1 if vt_idx > 0 else len(raw_vt) + vt_idx
                    uv = raw_vt[resolved] if 0 <= resolved < len(raw_vt) else (0.0, 0.0)
                else:
                    uv = (0.0, 0.0)
                poly.append(len(out_uvs))
                out_uvs.append(uv)
            for idx in range(1, len(poly) - 1):
                faces.append((poly[0], poly[idx], poly[idx + 1]))
    if not out_uvs or not faces:
        raise ValueError(f"No UV faces found in OBJ '{path.name}'.")
    return out_uvs, faces


def build_demo_pbr_texture_set(
    size: int = 256,
) -> Tuple[TextureSetDocument, List[Tuple[float, float]], List[Tuple[int, int, int]]]:
    """Generate an immediately editable armor-plate PBR Texture Set with UV island gutter."""
    dim = max(64, int(size))
    yy, xx = np.mgrid[0:dim, 0:dim].astype(np.float32)
    u = xx / np.float32(max(1, dim - 1))
    v = yy / np.float32(max(1, dim - 1))

    brushed = 0.5 + 0.08 * np.sin(yy * np.float32(0.75)) + 0.04 * np.cos(xx * np.float32(0.25))
    panel = ((np.abs(u - 0.5) < 0.28) & (np.abs(v - 0.5) < 0.28)).astype(np.float32)

    albedo = np.zeros((dim, dim, 4), dtype=np.uint8)
    albedo[..., 0] = np.clip(np.round((0.36 + 0.24 * brushed + 0.14 * panel) * 255.0), 0, 255).astype(np.uint8)
    albedo[..., 1] = np.clip(np.round((0.38 + 0.22 * brushed + 0.10 * panel) * 255.0), 0, 255).astype(np.uint8)
    albedo[..., 2] = np.clip(np.round((0.43 + 0.20 * brushed + 0.05 * panel) * 255.0), 0, 255).astype(np.uint8)
    albedo[..., 3] = 255

    material = np.zeros((dim, dim, 4), dtype=np.uint8)
    # Non-trivial R/A packed shader mask channels to exercise byte-exact preservation.
    material[..., 0] = 180
    material[..., 1] = np.clip(np.round((0.52 - 0.22 * panel) * 255.0), 0, 255).astype(np.uint8)
    material[..., 2] = np.clip(np.round((0.25 + 0.65 * panel) * 255.0), 0, 255).astype(np.uint8)
    material[..., 3] = 210

    normal = np.zeros((dim, dim, 4), dtype=np.uint8)
    normal[..., 0] = 128
    normal[..., 1] = 128
    normal[..., 2] = 255
    normal[..., 3] = 255

    ao = np.clip(np.round((0.88 + 0.10 * panel) * 255.0), 0, 255).astype(np.uint8)
    doc = unpack_packed_maps_to_texture_set(
        dim,
        dim,
        {"albedo": albedo, "material": material, "normal": normal, "ao": ao},
    )
    doc.layers.append(
        TextureSetLayer(
            layer_id="layer-paint-1",
            name="Paint Layer 1",
            kind="paint",
            visible=True,
            opacity=1.0,
            enabled_channels=frozenset({"base_color", "roughness", "metalness"}),
            channel_blend_modes={"base_color": "normal", "roughness": "normal", "metalness": "normal"},
        )
    )
    doc.layers.append(
        TextureSetLayer(
            layer_id="layer-tint-fill",
            name="Warm Patina Fill",
            kind="fill",
            visible=False,
            opacity=0.35,
            enabled_channels=frozenset({"base_color"}),
            channel_blend_modes={"base_color": "overlay"},
            fill_values={"base_color": (0.82, 0.56, 0.24, 1.0)},
        )
    )

    grid = 8
    uvs: List[Tuple[float, float]] = []
    faces: List[Tuple[int, int, int]] = []
    for r in range(grid + 1):
        for c in range(grid + 1):
            uvs.append((0.12 + 0.76 * (c / grid), 0.12 + 0.76 * (r / grid)))
    stride = grid + 1
    for r in range(grid):
        for c in range(grid):
            i0 = r * stride + c
            i1 = i0 + 1
            i2 = (r + 1) * stride + c
            i3 = i2 + 1
            faces.append((i0, i1, i3))
            faces.append((i0, i3, i2))
    return doc, uvs, faces


def _clone_document(doc: TextureSetDocument) -> TextureSetDocument:
    cloned_layers: List[TextureSetLayer] = []
    for layer in doc.layers:
        cloned_layers.append(
            TextureSetLayer(
                layer_id=layer.layer_id,
                name=layer.name,
                kind=layer.kind,
                visible=layer.visible,
                opacity=float(layer.opacity),
                enabled_channels=frozenset(layer.enabled_channels),
                channel_blend_modes=dict(layer.channel_blend_modes),
                fill_values={k: tuple(v) for k, v in layer.fill_values.items()},
                channel_pixels={k: arr.copy() for k, arr in layer.channel_pixels.items()},
                mask=None if layer.mask is None else layer.mask.copy(),
                mask_enabled=bool(layer.mask_enabled),
                mask_inverted=bool(layer.mask_inverted),
            )
        )
    return TextureSetDocument(
        width=doc.width,
        height=doc.height,
        base_channels={k: arr.copy() for k, arr in doc.base_channels.items()},
        layers=cloned_layers,
        source_maps={k: arr.copy() for k, arr in doc.source_maps.items()},
        two_channel_normal=doc.two_channel_normal,
    )


def _match_size_rgba(rgba: np.ndarray, width: int, height: int) -> np.ndarray:
    if rgba.shape[1] == width and rgba.shape[0] == height:
        return rgba
    interp = "area" if (width < rgba.shape[1] or height < rgba.shape[0]) else "linear"
    return _resize_rgba_premultiplied(rgba, width, height, interp)


def _render_pbr_preview_rgba(
    composited: Mapping[str, np.ndarray],
    width: int,
    height: int,
    *,
    normal_y_inverted: bool = False,
) -> np.ndarray:
    base_u8 = composited.get("base_color")
    if base_u8 is None:
        return np.full((height, width, 4), 128, dtype=np.uint8)
    base_srgb = base_u8[..., :3].astype(np.float32) / np.float32(255.0)
    albedo = np.power(np.clip(base_srgb, 0.0, 1.0), 2.2)

    rough = composited["roughness"].astype(np.float32) / np.float32(255.0) if "roughness" in composited else np.full((height, width), 0.5, dtype=np.float32)
    metal = composited["metalness"].astype(np.float32) / np.float32(255.0) if "metalness" in composited else np.zeros((height, width), dtype=np.float32)
    ao = composited["ao"].astype(np.float32) / np.float32(255.0) if "ao" in composited else np.ones((height, width), dtype=np.float32)

    if "normal" in composited:
        nrm = composited["normal"][..., :3].astype(np.float32) / np.float32(127.5) - np.float32(1.0)
        if normal_y_inverted:
            nrm = nrm.copy()
            nrm[..., 1] = -nrm[..., 1]
        nlen = np.linalg.norm(nrm, axis=-1, keepdims=True)
        nrm = np.where(nlen > 1e-5, nrm / np.where(nlen > 1e-5, nlen, 1.0), np.array([0.0, 0.0, 1.0], dtype=np.float32))
    else:
        nrm = np.zeros((height, width, 3), dtype=np.float32)
        nrm[..., 2] = 1.0

    l_dir = np.array([0.45, 0.35, 0.82], dtype=np.float32)
    l_dir /= np.linalg.norm(l_dir)
    v_dir = np.array([0.0, 0.0, 1.0], dtype=np.float32)
    h_dir = l_dir + v_dir
    h_dir /= np.linalg.norm(h_dir)

    ndotl = np.clip(np.sum(nrm * l_dir[None, None, :], axis=-1), 0.0, 1.0)
    ndoth = np.clip(np.sum(nrm * h_dir[None, None, :], axis=-1), 0.0, 1.0)
    spec_power = np.clip(2.0 / np.maximum(0.06, rough * rough) - 2.0, 4.0, 180.0)
    f0 = 0.04 * (1.0 - metal[..., None]) + albedo * metal[..., None]
    diffuse_weight = (1.0 - metal) * np.float32(0.85)
    diffuse = albedo * diffuse_weight[..., None] * (ndotl * 0.92 + 0.16 * ao)[..., None]
    spec_lobe = (np.power(ndoth, spec_power) * ((spec_power + 2.0) / 16.0) * ndotl)[..., None]
    linear = diffuse + f0 * spec_lobe + albedo * metal[..., None] * (0.14 * ao)[..., None]
    srgb = np.power(np.clip(linear, 0.0, 1.0), 1.0 / 2.2)

    out = np.empty((height, width, 4), dtype=np.uint8)
    out[..., :3] = np.clip(np.round(srgb * 255.0), 0, 255).astype(np.uint8)
    out[..., 3] = base_u8[..., 3]
    return out


_EXPORT_DDS_SPECS: Dict[str, Tuple[str, str, str]] = {
    "albedo": ("BC7_UNORM_SRGB", "assume_srgb", "default"),
    "material": ("BC7_UNORM", "ignore_srgb_metadata", "separate"),
    "normal": ("BC5_UNORM", "ignore_srgb_metadata", "separate"),
    "ao": ("BC4_UNORM", "ignore_srgb_metadata", "separate"),
    "height": ("BC4_UNORM", "ignore_srgb_metadata", "separate"),
    "opacity": ("BC4_UNORM", "ignore_srgb_metadata", "separate"),
    "layer_mask": ("BC4_UNORM", "ignore_srgb_metadata", "separate"),
    "emissive": ("BC7_UNORM_SRGB", "assume_srgb", "default"),
}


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
    """Composite, apply seam dilation per channel, pack into CDMW DDS roles, and export files."""
    composited = composite_texture_set(doc)
    steps = max(0, int(dilation_px))
    coverage: Optional[np.ndarray] = None
    if steps > 0 and uvs and faces:
        uv_arr = np.asarray(uvs, dtype=np.float32)
        idx_arr = np.asarray(faces, dtype=np.int64).reshape(-1)
        candidate_coverage = rasterize_uv_coverage_mask(doc.width, doc.height, uv_arr, idx_arr)
        if np.any(candidate_coverage):
            coverage = candidate_coverage
            for ch, arr in list(composited.items()):
                composited[ch] = dilate_uv_seams(
                    arr,
                    coverage,
                    radius=steps,
                    preserve_alpha=(ch == "base_color"),
                    renormalize_normal=(ch == "normal"),
                )
    packed = pack_texture_set_to_maps(
        doc,
        composited,
        coverage_mask=coverage,
        dilation_px=steps,
    )
    target_dir = Path(out_dir).expanduser().resolve()
    from cdmw.core.protected_roots import check_writable

    check_writable(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    clean_stem = str(stem or "pbr_studio").strip() or "pbr_studio"
    suffix_map = {
        "albedo": "_albedo",
        "material": "_materialTexture",
        "normal": "_normal",
        "ao": "_ao",
        "height": "_height",
        "emissive": "_emissive",
        "opacity": "_opacity",
        "layer_mask": "_layerMask",
    }
    planned_outputs: list[tuple[str, str, np.ndarray]] = []
    for key, arr in packed.items():
        if key not in suffix_map:
            continue
        rgba = arr if arr.ndim == 3 else np.dstack([arr, arr, arr, np.full_like(arr, 255)])
        role_stem = f"{clean_stem}{suffix_map[key]}"
        if export_png:
            check_writable(target_dir / f"{role_stem}.png")
        if export_dds:
            check_writable(target_dir / f"{role_stem}.dds")
        planned_outputs.append((key, role_stem, rgba))

    from cdmw.core.texture_native import encode_dds_with_directxtex, find_directxtex_texture_binary

    use_native = bool(export_dds and compressed and find_directxtex_texture_binary() is not None)
    mip_count = max_mips_for_size(doc.width, doc.height)
    written: Dict[str, Path] = {}
    with tempfile.TemporaryDirectory(prefix="cdmw-pbr-export-") as temp_dir:
        temp_root = Path(temp_dir)
        for key, role_stem, rgba in planned_outputs:
            png_for_dds: Optional[Path] = None
            if export_png:
                png_path = target_dir / f"{role_stem}.png"
                Image.fromarray(rgba, mode="RGBA").save(png_path)
                written[f"{key}_png"] = png_path
                png_for_dds = png_path
            if export_dds:
                dds_path = target_dir / f"{role_stem}.dds"
                if use_native:
                    if png_for_dds is None:
                        png_for_dds = temp_root / f"{role_stem}.png"
                        Image.fromarray(rgba, mode="RGBA").save(png_for_dds)
                    dds_fmt, color_policy, alpha_policy = _EXPORT_DDS_SPECS.get(
                        key, ("BC7_UNORM", "ignore_srgb_metadata", "separate")
                    )
                    report = encode_dds_with_directxtex(
                        png_for_dds,
                        dds_path,
                        dds_format=dds_fmt,
                        width=doc.width,
                        height=doc.height,
                        mip_count=mip_count,
                        overwrite=True,
                        source_color_policy=color_policy,
                        mip_alpha_policy=alpha_policy,
                    )
                    if not report or not dds_path.is_file():
                        raise RuntimeError(f"Native DirectXTex DDS encode failed for '{key}'.")
                else:
                    write_rgba8_dds(dds_path, rgba, srgb=(key in {"albedo", "emissive"}))
                written[f"{key}_dds"] = dds_path
    return written


@dataclass(slots=True)
class PbrStudioBrush:
    radius_px: float = 14.0
    hardness: float = 0.75
    opacity: float = 0.90
    color_rgb: Tuple[int, int, int] = (205, 92, 48)
    roughness: float = 0.35
    metalness: float = 0.85
    paint_base_color: bool = True
    paint_roughness: bool = True
    paint_metalness: bool = True


class PbrStudioState:
    """Editable multi-channel PBR Texture-Set session with undo/redo and UV overlay cache."""

    def __init__(self, max_history: int = 24) -> None:
        self._max_history = max(4, int(max_history))
        self.brush = PbrStudioBrush()
        self.view_channel: str = "pbr_preview"
        self.normal_y_inverted: bool = False
        self.show_uv_wireframe: bool = True
        self.show_uv_overlap: bool = False
        self.uv_layout_revision: int = 0
        self.uv_overlap: Optional[UvOverlapResult] = None
        self._uv_overlap_key: Optional[UvOverlapKey] = None
        self.seam_dilation_px: int = 8
        self.mesh_path: Optional[Path] = None
        self.source_paths: Dict[str, Path] = {}
        self.uvs: List[Tuple[float, float]] = []
        self.faces: List[Tuple[int, int, int]] = []
        self._wireframe_key: Optional[Tuple[int, int, int, int]] = None
        self._wireframe_cache: Optional[np.ndarray] = None
        self.undo_stack: List[TextureSetDocument] = []
        self.redo_stack: List[TextureSetDocument] = []
        self.document: TextureSetDocument = TextureSetDocument(width=256, height=256)
        self.active_layer_id: str = ""
        self.load_demo()

    def load_demo(self, size: int = 256) -> None:
        doc, uvs, faces = build_demo_pbr_texture_set(size=size)
        self.document = doc
        self.uvs = uvs
        self.faces = faces
        self.mesh_path = None
        self.source_paths.clear()
        self.active_layer_id = doc.layers[0].layer_id if doc.layers else ""
        self.undo_stack.clear()
        self.redo_stack.clear()
        self._wireframe_key = None
        self._wireframe_cache = None
        self._new_uv_layout()

    def _resize_existing_layers(
        self,
        layers: Sequence[TextureSetLayer],
        target_w: int,
        target_h: int,
    ) -> List[TextureSetLayer]:
        preserved: List[TextureSetLayer] = []
        for layer in layers:
            next_pixels: Dict[str, np.ndarray] = {}
            for ch, arr in layer.channel_pixels.items():
                if arr.shape[1] == target_w and arr.shape[0] == target_h:
                    next_pixels[ch] = arr.copy()
                else:
                    src_u8 = np.clip(np.round(arr * np.float32(255.0)), 0.0, 255.0).astype(np.uint8)
                    interp = "area" if (target_w < arr.shape[1] or target_h < arr.shape[0]) else "linear"
                    res_u8 = _resize_rgba_premultiplied(src_u8, target_w, target_h, interp)
                    next_pixels[ch] = res_u8.astype(np.float32) / np.float32(255.0)
            next_mask = None
            if layer.mask is not None:
                if layer.mask.shape[1] == target_w and layer.mask.shape[0] == target_h:
                    next_mask = layer.mask.copy()
                else:
                    mask_u8 = np.clip(np.round(layer.mask * np.float32(255.0)), 0.0, 255.0).astype(np.uint8)
                    interp = "area" if (target_w < layer.mask.shape[1] or target_h < layer.mask.shape[0]) else "linear"
                    next_mask = _resize_rgba_premultiplied(mask_u8, target_w, target_h, interp).astype(np.float32) / np.float32(255.0)
            preserved.append(
                TextureSetLayer(
                    layer_id=layer.layer_id,
                    name=layer.name,
                    kind=layer.kind,
                    visible=layer.visible,
                    opacity=float(layer.opacity),
                    enabled_channels=frozenset(layer.enabled_channels),
                    channel_blend_modes=dict(layer.channel_blend_modes),
                    fill_values={k: tuple(v) for k, v in layer.fill_values.items()},
                    channel_pixels=next_pixels,
                    mask=next_mask,
                    mask_enabled=bool(layer.mask_enabled),
                    mask_inverted=bool(layer.mask_inverted),
                )
            )
        return preserved

    def apply_loaded_maps(self, loaded_maps: Mapping[str, Tuple[Path, np.ndarray]]) -> None:
        """Apply already-decoded image buffers onto session state on the UI thread."""
        if not loaded_maps:
            raise ValueError("Select at least one albedo, material, or normal texture map.")
        loaded: Dict[str, np.ndarray] = {}
        first_size: Optional[Tuple[int, int]] = None
        for role, (path, rgba) in loaded_maps.items():
            arr = np.asarray(rgba, dtype=np.uint8).copy()
            if first_size is None:
                first_size = (int(arr.shape[1]), int(arr.shape[0]))
            loaded[role] = arr
            self.source_paths[role] = Path(path)

        # Keep existing working resolution if another user map is already loaded,
        # otherwise adopt the largest loaded map dimension so higher-res base color is not shrunk.
        if self.document is not None and any(r not in loaded for r in self.document.source_maps):
            w = max(int(self.document.width), max(int(arr.shape[1]) for arr in loaded.values()))
            h = max(int(self.document.height), max(int(arr.shape[0]) for arr in loaded.values()))
        else:
            w = max(int(arr.shape[1]) for arr in loaded.values())
            h = max(int(arr.shape[0]) for arr in loaded.values())

        sources: Dict[str, np.ndarray] = {}
        for role in tuple(dict.fromkeys([*tuple(self.document.source_maps.keys() if self.document is not None else ()), *loaded.keys()])):
            if role in loaded:
                sources[role] = _match_size_rgba(loaded[role], w, h)
            elif self.document is not None and role in self.document.source_maps:
                sources[role] = _match_size_rgba(self.document.source_maps[role].copy(), w, h)

        two_ch_normal = (
            ("normal" in loaded and bool(np.all(loaded["normal"][..., 2] == 0)))
            or (
                "normal" not in loaded
                and "normal" in sources
                and self.document is not None
                and bool(self.document.two_channel_normal)
            )
        )
        doc = unpack_packed_maps_to_texture_set(w, h, sources, two_channel_normal=two_ch_normal)
        had_existing = self.document is not None and bool(self.document.layers)
        if had_existing:
            self.push_undo()
            doc.layers.extend(self._resize_existing_layers(self.document.layers, w, h))
        else:
            doc.layers.append(
                TextureSetLayer(
                    layer_id=f"layer-{uuid4().hex[:8]}",
                    name="Paint Layer 1",
                    kind="paint",
                    visible=True,
                    opacity=1.0,
                    enabled_channels=frozenset({"base_color", "roughness", "metalness"}),
                )
            )
        self.document = doc
        self._ensure_valid_active_layer()
        self._wireframe_key = None
        self._wireframe_cache = None
        self._new_uv_layout()

    def open_texture_set(self, loaded_maps: Mapping[str, Tuple[Path, np.ndarray]]) -> None:
        """Start over on one texture's maps: no demo layers, and no demo UVs without a mesh."""
        if not loaded_maps:
            raise ValueError("Select at least one albedo, material, or normal texture map.")
        self.document = TextureSetDocument(width=1, height=1)
        self.source_paths.clear()
        if self.mesh_path is None:
            self.uvs, self.faces = [], []
        self.apply_loaded_maps(loaded_maps)
        self.undo_stack.clear()
        self.redo_stack.clear()

    def has_edits(self) -> bool:
        return bool(self.undo_stack)

    def load_packed_maps(
        self,
        *,
        albedo_path: Optional[Path] = None,
        material_path: Optional[Path] = None,
        normal_path: Optional[Path] = None,
    ) -> None:
        paths_map = {"albedo": albedo_path, "material": material_path, "normal": normal_path}
        loaded_maps: Dict[str, Tuple[Path, np.ndarray]] = {}
        for role, p in paths_map.items():
            if p is None:
                continue
            loaded_maps[role] = (Path(p), load_image_rgba8(p))
        self.apply_loaded_maps(loaded_maps)

    def apply_loaded_mesh_uvs(
        self,
        path: Path | str,
        uvs: List[Tuple[float, float]],
        faces: List[Tuple[int, int, int]],
    ) -> int:
        self.uvs = uvs
        self.faces = faces
        self.mesh_path = Path(path).expanduser().resolve()
        self._wireframe_key = None
        self._wireframe_cache = None
        self._new_uv_layout()
        return len(faces)

    def load_mesh_uv_file(self, path: Path | str) -> int:
        uvs, faces = load_mesh_uvs(path)
        return self.apply_loaded_mesh_uvs(path, uvs, faces)

    def _new_uv_layout(self) -> None:
        self.uv_layout_revision += 1
        self.uv_overlap = None
        self._uv_overlap_key = None

    def uv_overlap_key(self) -> UvOverlapKey:
        return (self.document.width, self.document.height, self.uv_layout_revision)

    def uv_overlap_inputs(self) -> Tuple[UvOverlapKey, int, int, List[Tuple[float, float]], List[Tuple[int, int, int]]]:
        """A snapshot of what ``compute_layout_overlap`` needs, safe to hand to a worker."""
        return (self.uv_overlap_key(), self.document.width, self.document.height,
                list(self.uvs), list(self.faces))

    def set_uv_overlap(self, key: UvOverlapKey, result: Optional[UvOverlapResult]) -> bool:
        """Keep a worker's result unless the layout changed while it ran."""
        if key != self.uv_overlap_key():
            return False
        self.uv_overlap = result
        self._uv_overlap_key = key
        return True

    def current_uv_overlap(self) -> Optional[UvOverlapResult]:
        return self.uv_overlap if self._uv_overlap_key == self.uv_overlap_key() else None

    def push_undo(self) -> None:
        self.undo_stack.append(_clone_document(self.document))
        if len(self.undo_stack) > self._max_history:
            del self.undo_stack[0]
        self.redo_stack.clear()

    def undo(self) -> bool:
        if not self.undo_stack:
            return False
        self.redo_stack.append(_clone_document(self.document))
        self.document = self.undo_stack.pop()
        self._ensure_valid_active_layer()
        return True

    def redo(self) -> bool:
        if not self.redo_stack:
            return False
        self.undo_stack.append(_clone_document(self.document))
        self.document = self.redo_stack.pop()
        self._ensure_valid_active_layer()
        return True

    def _ensure_valid_active_layer(self) -> Optional[TextureSetLayer]:
        for layer in self.document.layers:
            if layer.layer_id == self.active_layer_id:
                return layer
        if self.document.layers:
            self.active_layer_id = self.document.layers[-1].layer_id
            return self.document.layers[-1]
        self.active_layer_id = ""
        return None

    def active_layer(self) -> Optional[TextureSetLayer]:
        return self._ensure_valid_active_layer()

    def add_paint_layer(self, name: Optional[str] = None) -> TextureSetLayer:
        self.push_undo()
        layer = TextureSetLayer(
            layer_id=f"paint-{uuid4().hex[:8]}",
            name=name or f"Paint Layer {len(self.document.layers) + 1}",
            kind="paint",
            visible=True,
            opacity=1.0,
            enabled_channels=frozenset({"base_color", "roughness", "metalness"}),
        )
        self.document.layers.append(layer)
        self.active_layer_id = layer.layer_id
        return layer

    def add_fill_layer(
        self,
        name: Optional[str] = None,
        *,
        blend_mode: str = "overlay",
        fill_color: Tuple[float, float, float, float] = (0.85, 0.55, 0.25, 1.0),
        fill_roughness: float = 0.45,
        fill_metalness: float = 0.0,
    ) -> TextureSetLayer:
        if blend_mode not in SUPPORTED_BLEND_MODES:
            blend_mode = "normal"
        self.push_undo()
        layer = TextureSetLayer(
            layer_id=f"fill-{uuid4().hex[:8]}",
            name=name or f"Fill Layer {len(self.document.layers) + 1}",
            kind="fill",
            visible=True,
            opacity=0.65,
            enabled_channels=frozenset({"base_color", "roughness", "metalness"}),
            channel_blend_modes={"base_color": blend_mode, "roughness": blend_mode, "metalness": blend_mode},
            fill_values={
                "base_color": fill_color,
                "roughness": (fill_roughness,),
                "metalness": (fill_metalness,),
            },
        )
        self.document.layers.append(layer)
        self.active_layer_id = layer.layer_id
        return layer

    def remove_layer(self, layer_id: str) -> bool:
        idx = next((i for i, l in enumerate(self.document.layers) if l.layer_id == layer_id), -1)
        if idx < 0:
            return False
        self.push_undo()
        del self.document.layers[idx]
        self._ensure_valid_active_layer()
        return True

    def move_layer(self, layer_id: str, delta: int) -> bool:
        idx = next((i for i, l in enumerate(self.document.layers) if l.layer_id == layer_id), -1)
        new_idx = idx + int(delta)
        if idx < 0 or new_idx < 0 or new_idx >= len(self.document.layers):
            return False
        self.push_undo()
        layers = self.document.layers
        layers[idx], layers[new_idx] = layers[new_idx], layers[idx]
        return True

    def _target_paint_layer(self) -> TextureSetLayer:
        current = self.active_layer()
        if current is not None and current.kind == "paint":
            return current
        layer = TextureSetLayer(
            layer_id=f"paint-{uuid4().hex[:8]}",
            name=f"Paint Layer {len(self.document.layers) + 1}",
            kind="paint",
            visible=True,
            opacity=1.0,
            enabled_channels=frozenset({"base_color", "roughness", "metalness"}),
        )
        self.document.layers.append(layer)
        self.active_layer_id = layer.layer_id
        return layer

    def paint_dab_uv(self, u: float, v: float) -> bool:
        """Stamp one circular multi-channel brush dab at normalized UV coordinates."""
        w, h = self.document.width, self.document.height
        radius = max(1.0, float(self.brush.radius_px))
        cx = float(u) * float(w) - 0.5
        cy = float(v) * float(h) - 0.5
        x0 = max(0, int(np.floor(cx - radius - 1.0)))
        x1 = min(w - 1, int(np.ceil(cx + radius + 1.0)))
        y0 = max(0, int(np.floor(cy - radius - 1.0)))
        y1 = min(h - 1, int(np.ceil(cy + radius + 1.0)))
        if x0 > x1 or y0 > y1:
            return False

        ys, xs = np.mgrid[y0 : y1 + 1, x0 : x1 + 1].astype(np.float32)
        dist = np.sqrt((xs - cx) ** 2 + (ys - cy) ** 2) / np.float32(radius)
        if not np.any(dist <= 1.0):
            return False
        hardness = max(0.05, min(0.99, float(self.brush.hardness)))
        falloff = np.where(dist <= hardness, 1.0, np.clip((1.0 - dist) / (1.0 - hardness), 0.0, 1.0))
        alpha = (falloff * falloff) * np.float32(max(0.0, min(1.0, self.brush.opacity)))

        layer = self._target_paint_layer()
        targets: Dict[str, Tuple[float, float, float]] = {}
        if self.brush.paint_base_color:
            r, g, b = self.brush.color_rgb
            targets["base_color"] = (r / 255.0, g / 255.0, b / 255.0)
        if self.brush.paint_roughness:
            rv = max(0.0, min(1.0, float(self.brush.roughness)))
            targets["roughness"] = (rv, rv, rv)
        if self.brush.paint_metalness:
            mv = max(0.0, min(1.0, float(self.brush.metalness)))
            targets["metalness"] = (mv, mv, mv)
        if not targets:
            return False

        layer.enabled_channels = layer.enabled_channels | frozenset(targets.keys())
        for ch, rgb in targets.items():
            buf = layer.channel_pixels.get(ch)
            if buf is None or buf.shape != (h, w, 4):
                buf = np.zeros((h, w, 4), dtype=np.float32)
                layer.channel_pixels[ch] = buf
            patch = buf[y0 : y1 + 1, x0 : x1 + 1]
            # Porter-Duff source-over in straight alpha on the paint layer
            src_a = alpha
            dst_a = patch[..., 3]
            out_a = src_a + dst_a * (1.0 - src_a)
            safe_out_a = np.where(out_a > 1e-6, out_a, 1.0)
            src_rgb = np.array(rgb, dtype=np.float32)[None, None, :]
            out_rgb = (src_rgb * src_a[..., None] + patch[..., :3] * (dst_a * (1.0 - src_a))[..., None]) / safe_out_a[..., None]
            patch[..., :3] = np.where(src_a[..., None] > 1e-6, out_rgb, patch[..., :3])
            patch[..., 3] = np.clip(out_a, 0.0, 1.0)
        return True

    def paint_stroke_uv(
        self,
        points: Sequence[Tuple[float, float]],
        *,
        skip_first: bool = False,
    ) -> bool:
        if not points:
            return False
        w, h = max(1, int(self.document.width)), max(1, int(self.document.height))
        touched = False
        prev_x = points[0][0] * float(w) - 0.5
        prev_y = points[0][1] * float(h) - 0.5
        if not skip_first:
            touched |= self.paint_dab_uv(points[0][0], points[0][1])
        step = max(1.0, self.brush.radius_px * 0.35)
        for u, v in points[1:]:
            nx = u * float(w) - 0.5
            ny = v * float(h) - 0.5
            dist = float(np.hypot(nx - prev_x, ny - prev_y))
            n_steps = max(1, int(np.ceil(dist / step)))
            for s in range(1, n_steps + 1):
                t = s / n_steps
                iu = ((prev_x + (nx - prev_x) * t) + 0.5) / float(w)
                iv = ((prev_y + (ny - prev_y) * t) + 0.5) / float(h)
                touched |= self.paint_dab_uv(iu, iv)
            prev_x, prev_y = nx, ny
        return touched

    def render_channel_rgba8(self, channel: Optional[str] = None) -> np.ndarray:
        """Render selected PBR channel (or shaded PBR preview) plus optional UV wireframe."""
        view = channel or self.view_channel
        w, h = self.document.width, self.document.height
        composited = composite_texture_set(self.document)
        if view == "pbr_preview":
            out = _render_pbr_preview_rgba(composited, w, h, normal_y_inverted=self.normal_y_inverted)
        elif view in composited:
            arr = composited[view]
            if arr.ndim == 2:
                out = np.dstack([arr, arr, arr, np.full_like(arr, 255)])
            else:
                out = arr.copy()
        else:
            out = _render_pbr_preview_rgba(composited, w, h, normal_y_inverted=self.normal_y_inverted)

        if self.show_uv_wireframe and self.uvs and self.faces:
            key = (w, h, len(self.uvs), len(self.faces))
            if self._wireframe_key != key or self._wireframe_cache is None:
                self._wireframe_cache = rasterize_uv_wireframe(
                    w, h, np.asarray(self.uvs, dtype=np.float32), np.asarray(self.faces, dtype=np.int64),
                    color=(255, 224, 130, 165),
                )
                self._wireframe_key = key
            wf = self._wireframe_cache
            alpha = wf[..., 3:4].astype(np.float32) / np.float32(255.0)
            blended = out[..., :3].astype(np.float32) * (1.0 - alpha) + wf[..., :3].astype(np.float32) * alpha
            out[..., :3] = np.clip(np.round(blended), 0, 255).astype(np.uint8)
        overlap = self.current_uv_overlap()
        if self.show_uv_overlap and overlap is not None:
            out = blend_uv_overlap_tint(out, overlap)
        return out

    def export_packed_set(
        self,
        out_dir: Path | str,
        stem: str = "pbr_studio_export",
        *,
        export_dds: bool = True,
        export_png: bool = True,
    ) -> Dict[str, Path]:
        return export_packed_pbr_set(
            self.document,
            out_dir,
            stem,
            uvs=self.uvs,
            faces=self.faces,
            dilation_px=self.seam_dilation_px,
            export_dds=export_dds,
            export_png=export_png,
        )
