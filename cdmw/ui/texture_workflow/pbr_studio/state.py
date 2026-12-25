"""Headless document state, UV layouts, brush stamping and undo for PBR Studio."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple
from uuid import uuid4

import numpy as np

from cdmw.domain.textures.editor_composite import _resize_rgba_premultiplied
from cdmw.domain.textures.texture_set import (
    SUPPORTED_BLEND_MODES,
    TextureSetDocument,
    TextureSetLayer,
    unpack_packed_maps_to_texture_set,
)
from cdmw.domain.textures.uv_wireframe_and_dilation import (
    UvOverlapResult,
    compute_uv_overlap,
    rasterize_uv_wireframe,
)
from cdmw.ui.texture_workflow.pbr_studio.export import export_packed_pbr_set
from cdmw.ui.texture_workflow.pbr_studio.history import (
    HistoryEntry,
    StrokeEdit,
    history_bytes,
    snapshot_document,
)
from cdmw.ui.texture_workflow.pbr_studio.image_files import load_image_rgba8, match_size_rgba
from cdmw.ui.texture_workflow.pbr_studio.render import Region, merge_regions, render_view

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


#: Memory that undo steps may hold; the oldest ones are forgotten beyond it.
HISTORY_BYTES = 768 * 1024 * 1024

PBR_STUDIO_CHANNELS: Tuple[Tuple[str, str], ...] = (
    ("pbr_preview", "PBR Preview"),
    ("base_color", "Base Color"),
    ("roughness", "Roughness"),
    ("metalness", "Metalness"),
    ("normal", "Normal"),
    ("ao", "AO"),
    ("height", "Height"),
)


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
            # OBJ counts V from the bottom of the texture, the game and this page from the top.
            raw_vt.append((float(parts[1]), 1.0 - float(parts[2])))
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
        self.is_demo: bool = False
        self.uvs: List[Tuple[float, float]] = []
        self.faces: List[Tuple[int, int, int]] = []
        self._wireframe_key: Optional[Tuple[int, int, int, int]] = None
        self._wireframe_cache: Optional[np.ndarray] = None
        self.undo_stack: List[HistoryEntry] = []
        self.redo_stack: List[HistoryEntry] = []
        self._saved_step: Optional[HistoryEntry] = None
        self._stroke: Optional[StrokeEdit] = None
        self._painted_region: Optional[Region] = None
        self.document: TextureSetDocument = TextureSetDocument(width=256, height=256)
        self.active_layer_id: str = ""
        self.load_demo()

    def load_demo(self, size: int = 256) -> None:
        doc, uvs, faces = build_demo_pbr_texture_set(size=size)
        self.document = doc
        self.uvs = uvs
        self.faces = faces
        self.mesh_path = None
        self.is_demo = True
        self.active_layer_id = doc.layers[0].layer_id if doc.layers else ""
        self.undo_stack.clear()
        self.redo_stack.clear()
        self._wireframe_key = None
        self._wireframe_cache = None
        self._new_uv_layout()

    @property
    def source_paths(self) -> Dict[str, Path]:
        """The file each opened map came from; part of the document, so that undo keeps them together."""
        return self.document.source_paths

    @property
    def has_material_map(self) -> bool:
        return "material" in self.document.source_maps

    def _leave_demo(self) -> None:
        """The first map of the user's own replaces the demo; only strokes they made stay."""
        demo = self.document
        painted = [layer for layer in demo.layers if layer.channel_pixels]
        self.document = TextureSetDocument(width=demo.width, height=demo.height, layers=painted)
        self.is_demo = False
        if self.mesh_path is None:
            self.uvs, self.faces = [], []
        # Roughness and metalness are painted into the material map, so they wait for one.
        self.brush.paint_roughness = self.brush.paint_metalness = False
        for layer in painted:
            layer.enabled_channels = frozenset(layer.channel_pixels)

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
        self.end_stroke()
        unsaved = self.has_unsaved_edits()
        self.push_undo()
        if self.is_demo:
            # Undo leads back to the maps the user opened, never to the demo.
            self.undo_stack.clear()
            self._leave_demo()
        previous = self.document
        loaded = {role: np.asarray(rgba, dtype=np.uint8) for role, (_path, rgba) in loaded_maps.items()}

        # Keep existing working resolution if another user map or painted layer is already there,
        # otherwise adopt the largest loaded map dimension so higher-res base color is not shrunk.
        widths = [int(arr.shape[1]) for arr in loaded.values()]
        heights = [int(arr.shape[0]) for arr in loaded.values()]
        if any(role not in loaded for role in previous.source_maps) or any(
            layer.channel_pixels for layer in previous.layers
        ):
            widths.append(int(previous.width))
            heights.append(int(previous.height))
        w, h = max(widths), max(heights)

        sources = {
            role: match_size_rgba(arr, w, h, straight_alpha=role != "albedo")
            for role, arr in {**previous.source_maps, **loaded}.items()
        }
        two_channel_normal = (
            bool(np.all(loaded["normal"][..., 2] == 0)) if "normal" in loaded else previous.two_channel_normal
        )
        doc = unpack_packed_maps_to_texture_set(w, h, sources, two_channel_normal=two_channel_normal)
        doc.source_paths = {**previous.source_paths, **{role: Path(path) for role, (path, _rgba) in loaded_maps.items()}}
        doc.layers.extend(self._resize_existing_layers(previous.layers, w, h))
        if not doc.layers:
            doc.layers.append(self._new_paint_layer(1))
        if "material" in loaded and "material" not in previous.source_maps:
            self.brush.paint_roughness = self.brush.paint_metalness = True
        self.document = doc
        if not unsaved:
            self.mark_saved()  # Opening a map changes nothing that would be lost.
        self._ensure_valid_active_layer()
        self._wireframe_key = None
        self._wireframe_cache = None
        self._new_uv_layout()

    def open_texture_set(self, loaded_maps: Mapping[str, Tuple[Path, np.ndarray]]) -> None:
        """Start over on one texture's maps: no demo layers, and no demo UVs without a mesh."""
        if not loaded_maps:
            raise ValueError("Select at least one albedo, material, or normal texture map.")
        self.end_stroke()
        self.document = TextureSetDocument(width=1, height=1)
        self.is_demo = False
        if self.mesh_path is None:
            self.uvs, self.faces = [], []
        # Roughness and metalness are painted into the material map; opening one turns them on.
        self.brush.paint_roughness = self.brush.paint_metalness = False
        self.undo_stack.clear()
        self.redo_stack.clear()
        self.apply_loaded_maps(loaded_maps)
        self.undo_stack.clear()
        self.redo_stack.clear()
        self.mark_saved()

    def _new_paint_layer(self, number: int, name: Optional[str] = None) -> TextureSetLayer:
        return TextureSetLayer(
            layer_id=f"paint-{uuid4().hex[:8]}",
            name=name or f"Paint Layer {number}",
            kind="paint",
            visible=True,
            opacity=1.0,
            enabled_channels=frozenset({"base_color", "roughness", "metalness"}),
        )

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
        self._remember(snapshot_document(self.document))

    def _remember(self, entry: HistoryEntry) -> None:
        self.undo_stack.append(entry)
        self.redo_stack.clear()
        while len(self.undo_stack) > self._max_history or (
            len(self.undo_stack) > 1 and history_bytes(self.undo_stack, self.document) > HISTORY_BYTES
        ):
            del self.undo_stack[0]

    def _step(self, source: List[HistoryEntry], target: List[HistoryEntry]) -> bool:
        self.end_stroke()
        if not source:
            return False
        entry = source.pop()
        if isinstance(entry, StrokeEdit):
            entry.swap(self.document)
            target.append(entry)
        else:
            target.append(self.document)
            self.document = entry
        self._ensure_valid_active_layer()
        return True

    def has_unsaved_edits(self) -> bool:
        """Layers and strokes on opened textures that no export has written yet."""
        return not self.is_demo and bool(self.undo_stack) and self.undo_stack[-1] is not self._saved_step

    def mark_saved(self) -> None:
        self._saved_step = self.undo_stack[-1] if self.undo_stack else None

    def undo(self) -> bool:
        return self._step(self.undo_stack, self.redo_stack)

    def redo(self) -> bool:
        return self._step(self.redo_stack, self.undo_stack)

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
        layer = self._new_paint_layer(len(self.document.layers) + 1, name)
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
            enabled_channels=(
                frozenset({"base_color", "roughness", "metalness"}) if self.has_material_map
                else frozenset({"base_color"})
            ),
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

    def begin_stroke(self) -> None:
        """Everything painted until `end_stroke` is one undo step."""
        self.end_stroke()
        layer = self.active_layer()
        if layer is not None and layer.kind == "paint":
            self._stroke = StrokeEdit(layer.layer_id, layer.enabled_channels)
            return
        layer = self._new_paint_layer(len(self.document.layers) + 1)
        self.document.layers.append(layer)
        self.active_layer_id = layer.layer_id
        self._stroke = StrokeEdit(layer.layer_id, layer.enabled_channels, new_layer=layer)

    def end_stroke(self) -> bool:
        """Close the stroke; False when it painted nothing."""
        stroke, self._stroke = self._stroke, None
        if stroke is None:
            return False
        if not stroke.tiles and not stroke.new_channels:
            if stroke.new_layer is not None:
                stroke.swap(self.document)
                self._ensure_valid_active_layer()
            return False
        self._remember(stroke)
        return True

    def take_painted_region(self) -> Optional[Region]:
        """The texels painted since the last call, for a redraw of only that part."""
        region, self._painted_region = self._painted_region, None
        return region

    def paint_dab_uv(self, u: float, v: float) -> bool:
        """Stamp one circular multi-channel brush dab at normalized UV coordinates.

        Outside `begin_stroke` and `end_stroke` the dab is an undo step of its own.
        """
        if self._stroke is None:
            self.begin_stroke()
            try:
                return self.paint_dab_uv(u, v)
            finally:
                self.end_stroke()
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

        stroke = self._stroke
        layer = next(item for item in self.document.layers if item.layer_id == stroke.layer_id)
        layer.enabled_channels = layer.enabled_channels | frozenset(targets.keys())
        self._painted_region = merge_regions(self._painted_region, (x0, y0, x1 + 1, y1 + 1))
        for ch, rgb in targets.items():
            buf = layer.channel_pixels.get(ch)
            if buf is None or buf.shape != (h, w, 4):
                buf = np.zeros((h, w, 4), dtype=np.float32)
                layer.channel_pixels[ch] = buf
                stroke.new_channels[ch] = None
            stroke.remember(ch, buf, x0, y0, x1 + 1, y1 + 1)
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
        if self._stroke is None:
            self.begin_stroke()
            try:
                return self.paint_stroke_uv(points, skip_first=skip_first)
            finally:
                self.end_stroke()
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

    def render_channel_rgba8(self, channel: Optional[str] = None, *, region: Optional[Region] = None) -> np.ndarray:
        """The chosen channel (or shaded PBR preview) with the UV overlays, whole or one region of it."""
        w, h = self.document.width, self.document.height
        wireframe = None
        if self.show_uv_wireframe and self.uvs and self.faces:
            key = (w, h, len(self.uvs), len(self.faces))
            if self._wireframe_key != key or self._wireframe_cache is None:
                self._wireframe_cache = rasterize_uv_wireframe(
                    w, h, np.asarray(self.uvs, dtype=np.float32), np.asarray(self.faces, dtype=np.int64),
                    color=(255, 224, 130, 165),
                )
                self._wireframe_key = key
            wireframe = self._wireframe_cache
        return render_view(
            self.document,
            channel or self.view_channel,
            region=region,
            normal_y_inverted=self.normal_y_inverted,
            wireframe=wireframe,
            overlap=self.current_uv_overlap() if self.show_uv_overlap else None,
        )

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
