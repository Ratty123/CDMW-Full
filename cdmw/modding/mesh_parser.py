"""PAM / PAMLOD / PAC mesh parser for Crimson Desert.

Parses Pearl Abyss 3D mesh files from PAZ archives into an intermediate
representation (vertices, UVs, normals, faces, materials, bones, weights)
that can be exported to OBJ, FBX, or rendered in the 3D preview.

Format overview (all share the 'PAR ' magic):
  PAM     — static meshes (objects, props, world geometry)
  PAMLOD  — LOD variants (5 quality levels per mesh)
  PAC     — skinned character meshes (with bone indices + weights)

Vertex positions are uint16-quantized and dequantized using the per-file
bounding box.  UVs are stored as float16 at vertex offset +8/+10.  Bone
weights (PAC only) follow the UV data: six influences per vertex, packed as
two u32 of 10-bit palette slots plus six u8 weights.  See the layout notes
beside the PAC_SKIN_* constants below.
"""

from __future__ import annotations

import os
import re
import struct
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .logging import get_logger

logger = get_logger("core.mesh_parser")

_NUMPY = None
_NUMPY_CHECKED = False


def _np_module():
    """numpy, or None where it is unavailable; scalar decode paths stay authoritative."""
    global _NUMPY, _NUMPY_CHECKED
    if not _NUMPY_CHECKED:
        try:
            import numpy
        except Exception:
            numpy = None
        _NUMPY = numpy
        _NUMPY_CHECKED = True
    return _NUMPY


def _reject_path_argument(data: object, function: str) -> None:
    """Fail loudly when a parser is handed a path instead of its payload.

    Every parser here takes bytes with a defaulted `filename`, so passing a path
    is valid Python. It then reads the path's own first characters as the magic
    number and raises "bad magic 'test'" or "bad magic 'C:\\U'", which accuses
    the asset rather than the caller. That message is convincing enough to be
    read as a corrupt or placeholder file.
    """
    if isinstance(data, (str, os.PathLike)):
        raise TypeError(
            f"{function}() takes the mesh payload as bytes, not a path. "
            f"Read it first: {function}(path.read_bytes(), str(path))"
        )


# ── Constants ────────────────────────────────────────────────────────

PAR_MAGIC = b"PAR "

# PAM header offsets
HDR_MESH_COUNT = 0x10
HDR_BBOX_MIN = 0x14
HDR_BBOX_MAX = 0x20
HDR_GEOM_OFF = 0x3C

# Submesh table
SUBMESH_TABLE = 0x410
SUBMESH_STRIDE = 0x218
SUBMESH_TEX_OFF = 0x10
SUBMESH_MAT_OFF = 0x110

# Global-buffer prefab constants
GLOBAL_VERT_BASE = 3068
PAM_IDX_OFF = 0x19840

# PAMLOD header offsets
PAMLOD_LOD_COUNT = 0x00
PAMLOD_GEOM_OFF = 0x04
PAMLOD_BBOX_MIN = 0x10
PAMLOD_BBOX_MAX = 0x1C
PAMLOD_ENTRY_TABLE = 0x50

# What a shipped PAMLOD states about its levels. Measured on every base and DLC PAMLOD of game
# 1.0.0.3446 (35,603 files, 203,025 levels); docs/crimson-desert-research.md section 5.1 has the
# evidence.
#
#   0x0C   u8 layout version: 4, except one file that uses 3
#   0x50   u32 level count again, then for each level: u32 ordinal (1-based), u32 part count,
#          that many 0x218-byte part records, and a variable-length trailer (cluster ranges and
#          bounds, not decoded here)
#   record u32 vertex count, u32 index count, u32 vertex element offset, u32 index element
#          offset (both running totals within the level), char texture[256], char material[256],
#          two f32
#   table  one entry per level, ending at most 12 bytes before the geometry offset. Version 4
#          stores u32 offset, u32 decoded size and u32 compressed size (0 once decoded), each
#          block starting where the previous one ends rounded up to 16. Version 3 stores the
#          offsets alone, and a block runs to the next one. The last block ends the file.
#   block  the level's vertex records, then its u16 indices, each part's indices local to it
#
# The name fields keep uninitialised bytes after their terminator. A material such as
# "boxleather\0fabric_09.dds\0" carries a stale texture suffix, so finding parts by scanning for
# ".dds" invented parts, split levels in the wrong place and then fitted a wrong stride to them.
#
# Nothing in the file names the vertex stride or attribute offsets. The block size fixes the
# stride exactly, and it is 20 bytes on every level of every file. Position (three u16 against
# the header bounds) at 0 and half-float UV at 8 are the fields decoded. 456 levels store NaN
# bit patterns (0x7FFF, 0xFFFF) in the UV field of their shipped records; those are authored.
PAMLOD_VERSION = 0x0C
PAMLOD_LEVEL_DESCRIPTORS = 0x54
PAMLOD_LEVEL_HEADER_SIZE = 8
PAMLOD_PART_RECORD_SIZE = 0x218
PAMLOD_PART_TEXTURE = 0x10
PAMLOD_PART_MATERIAL = 0x110
PAMLOD_PART_NAME_SIZE = 0x100
PAMLOD_BLOCK_TABLE_MAX_PADDING = 12
PAMLOD_VERTEX_STRIDE = 20

# PAC skeletal influences inside the 40-byte record: six in ordinary mode,
# four in cloth-guide mode (byte 39's low six bits below 63).
#
#   bytes 20-23  u32 little-endian, three 10-bit palette slots (influences 0,1,2)
#   bytes 24-27  u32 little-endian, three 10-bit palette slots (influences 3,4,5)
#   bytes 28-33  six u8 weights, sorted descending, summing to 255 (+/- u8 rounding)
#
# The top two bits of each u32 are unused. This is the same packing the vertex normal uses at
# byte 16, which is what the layout was hiding behind.
#
# A slot is NOT a skeleton bone index. It indexes the .pac's own bone palette -- a u16 count
# followed by that many u32 .pab bone-name hashes near the start of the file, see
# pac_bone_palette_candidates and resolve_pac_bone_palette.
#
# An earlier reading took bytes 20-23 as four u8 slots and concluded that only the first decoded,
# because the rest produced impossible pairings such as a forehead bone blended with a forearm.
# The packing explains every anomaly that reading ran into. Byte 21 is always a multiple of four
# because slot 0 never exceeds 255, so the two bits it contributes to byte 21 are always clear.
# Byte 23 never exceeds 12 because it carries only the top six bits of slot 2. And no byte holds
# influence 1 as an index because that index straddles bytes 21 and 22.
#
# Measured on cd_phw_00_nude_00_0001_damian.pac against phw_01.pab (448 bones, 206-entry palette),
# 13,740 vertices over three submeshes:
#   - weights sum to 255 +/- 2 on 13,740 of 13,740 records across six bytes; four bytes manages
#     only 1,365 of 2,078 on the head alone
#   - all six weight bytes are in descending order on every record
#   - every decoded slot lands inside the 206-entry palette; the four-u8 reading puts 3,672 of
#     them outside it
#   - each vertex sits a median 0.021-0.077 from the weighted centroid of its own bones, and
#     secondary bones are as close as the primary (median 0.088) where the four-u8 reading puts
#     them at a median of 0.532 on a 1.8-unit-tall figure
#   - 94.97% of sided influences on off-midline vertices name a bone on that vertex's own side
#   - exported as a rigged glTF and posed in Blender, bending the right upper arm moves 1,100 of
#     7,806 vertices, mean distance 0.266 from that bone against 0.847 for the vertices that stay
#     put; the hand moves 55, all within 0.036
#
# Two binding styles use these same fields, and only one needs a palette.
#
# Smooth-skinned meshes -- the character bodies -- spread each vertex over one to six influences
# and carry a bone palette. The body above splits 2145/2869/2851/2284/1830/1761 across influence
# counts one through six, and its palette resolves to 206 entries.
#
# Rigidly bound meshes -- props, accessories, vehicles -- put the whole weight on one influence and
# leave every slot at zero. Measured on cd_phm_00_bag_0050.pac (31 submeshes, 180,325 vertices) and
# cd_m0027_00_plundertank_00_0002.pac (9 submeshes, 178,392 vertices): every vertex is a single
# influence carrying the full 255, and slot 0 is the only slot value that ever appears. Both still
# satisfy the six-weight layout, summing to 255 on every record.
#
# Those files carry no character-rig bone hash at all: a whole-file search finds seven scattered
# coincidences in the accessory and none whatever in the 24 MB monster, so lowering
# pac_bone_palette_candidates' minimum_entries does not help and was tried down to one. Which bone
# such a mesh follows is not recorded in the PAC, and resolve_pac_bone_palette returning nothing for
# them is the right answer rather than a failure. Treat an unresolved palette as "rigid, bone named
# elsewhere" and not as an error; identifying that bone needs the prefab or attachment data outside
# the mesh.
#
# Not every rigid mesh is like that. A helmet, glasses or a mask is one influence on slot 0 too, and
# its palette is a single entry naming the rig bone it follows (cd_phw_00_hel_00_0151.pac: Bip01
# Head). A weapon embeds a bone record of its own (B_Weapon_0001) and its one-entry palette names
# that. The byte scan sees neither, because fewer than eight entries cannot be told from chance;
# decoded_pac_bone_palette reads the palette in place instead. Measured 2026-11-11 on the 6,687 PACs
# under character/model/1_pc: where both readings exist they agree on every one.
PAC_SKIN_SLOT_GROUPS = (20, 24)      # two u32 groups, three 10-bit slots each
PAC_SKIN_SLOT_BITS = 10
PAC_SKIN_SLOTS_PER_GROUP = 3
PAC_SKIN_SLOT_MASK = (1 << PAC_SKIN_SLOT_BITS) - 1
#: Palette slots carried as 10-bit fields in the two u32 groups at bytes 20-27.
PAC_SKIN_PALETTE_SLOTS = 6
#: Eight encoded weights: either six skeletal weights, or four skeletal and
#: four cloth-guide weights. Keep these raw-layout constants for record writers;
#: they are not a count of skeletal influences returned by the decoder.
PAC_SKIN_EXTRA_INFLUENCES = 2
PAC_SKIN_EXTRA_INDEX_OFFSET = 12
PAC_SKIN_INFLUENCES = PAC_SKIN_PALETTE_SLOTS + PAC_SKIN_EXTRA_INFLUENCES
PAC_SKIN_WEIGHT_OFFSET = 28
PAC_SKIN_RECORD_END = PAC_SKIN_WEIGHT_OFFSET + PAC_SKIN_INFLUENCES
#: Low six bits of byte 39: skeletal/guide blend; 63 disables the guide branch.
PAC_SKIN_GATE_OFFSET = 39
PAC_SKIN_GATE_MASK = 0x3F
PAC_SKIN_GATE_DISABLED = 63
#: What an ordinary record holds at bytes 12-15: the halves
#: ``(0.0, 1.0)``.
PAC_SKIN_EXTRA_INDEX_SENTINEL = b"\x00\x00\x00\x3c"
PAC_SKIN_MAX_BONE_INDEX = PAC_SKIN_SLOT_MASK
# There is no reserved slot value: a zero weight is what marks an influence unused, and slot 0
# is a real palette entry. The old layout's 0xFF sentinel was an artifact of reading the lane as
# four u8 and has no counterpart here.
PAC_SKIN_WEIGHT_LAYOUT = "pac_slot_u10x6"

# Stride candidates for auto-detection
STRIDE_CANDIDATES = [6, 8, 10, 12, 14, 16, 18, 20, 22, 24, 26, 28, 30, 32, 36, 40, 44, 48, 52, 56, 60, 64]


# ── Data structures ──────────────────────────────────────────────────

@dataclass
class MeshVertex:
    """Single vertex with position, UV, and optional bone data."""
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    u: float = 0.0
    v: float = 0.0
    nx: float = 0.0
    ny: float = 1.0
    nz: float = 0.0
    bone_indices: tuple[int, ...] = ()
    bone_weights: tuple[float, ...] = ()

@dataclass
class SubMesh:
    """A submesh within a PAM/PAC file."""
    name: str = ""
    material: str = ""
    texture: str = ""
    vertices: list[tuple[float, float, float]] = field(default_factory=list)
    uvs: list[tuple[float, float]] = field(default_factory=list)
    normals: list[tuple[float, float, float]] = field(default_factory=list)
    tangents: list[tuple[float, float, float]] = field(default_factory=list)
    faces: list[tuple[int, int, int]] = field(default_factory=list)
    bone_indices: list[tuple[int, ...]] = field(default_factory=list)
    bone_weights: list[tuple[float, ...]] = field(default_factory=list)
    source_vertex_map: list[int] = field(default_factory=list)
    source_vertex_map_authority: str = ""
    source_bone_palette: tuple[int, ...] = ()
    source_skin_weight_layout: str = ""
    vertex_count: int = 0
    face_count: int = 0
    source_vertex_offsets: list[int] = field(default_factory=list)
    source_index_offset: int = -1
    source_index_count: int = 0
    # Stored triple number (counted from ``source_index_offset``) of each entry
    # in ``faces``. The parser drops collapsed and out-of-range triples, so face
    # ``j`` is not always triple ``j``; writers address the file through this.
    # Empty when the mesh did not come from a PAC parse.
    source_face_slots: list[int] = field(default_factory=list)
    source_vertex_stride: int = 0
    source_descriptor_offset: int = -1
    source_bbox_min: tuple[float, float, float] = (0.0, 0.0, 0.0)
    source_bbox_extent: tuple[float, float, float] = (0.0, 0.0, 0.0)
    source_lod_count: int = 0
    # Original-relative lineage for a topology-changed submesh. ``None`` on every
    # parse and on every same-count workflow, which keeps their behaviour
    # unchanged; only an admitted topology edit fills it in. See
    # cdmw.domain.mesh.topology.
    topology_provenance: object | None = None
    # Decoded CharacterVertex colour R/G plus an authority flag. Empty means
    # unavailable; it is not interchangeable with display tint or cloth weights.
    shader_masks: list[tuple[float, float, float]] = field(default_factory=list)
    # Authored interchange channels; packed game shader masks remain separate.
    uv_sets: dict[int, list[tuple[float, float]]] = field(default_factory=dict)
    vertex_colors: list[tuple[float, float, float, float]] = field(default_factory=list)
    morph_targets: dict[str, list[tuple[float, float, float]]] = field(default_factory=dict)
    morph_normals: dict[str, list[tuple[float, float, float]]] = field(default_factory=dict)
    morph_tangents: dict[str, list[tuple[float, float, float]]] = field(default_factory=dict)
    morph_weights: dict[str, float] = field(default_factory=dict)
    interchange_material: dict = field(default_factory=dict)
    interchange_skin: dict = field(default_factory=dict)

@dataclass
class ParsedMesh:
    """Complete parsed mesh file."""
    path: str = ""
    format: str = ""  # "pam", "pamlod", "pac"
    bbox_min: tuple[float, float, float] = (0, 0, 0)
    bbox_max: tuple[float, float, float] = (0, 0, 0)
    submeshes: list[SubMesh] = field(default_factory=list)
    lod_levels: list[list[SubMesh]] = field(default_factory=list)  # PAMLOD only
    total_vertices: int = 0
    total_faces: int = 0
    has_uvs: bool = False
    has_bones: bool = False

@dataclass
class PreviewMesh:
    """Flattened buffers used by the Explorer preview."""
    format: str = ""
    vertices: list[tuple[float, float, float]] = field(default_factory=list)
    normals: list[tuple[float, float, float]] = field(default_factory=list)
    faces: list[tuple[int, int, int]] = field(default_factory=list)
    submesh_count: int = 0
    total_vertices: int = 0
    total_faces: int = 0

@dataclass
class PacDescriptor:
    """Per-submesh PAC metadata recovered from section 0."""
    name: str
    material: str
    bbox_min: tuple[float, float, float]
    bbox_extent: tuple[float, float, float]
    vertex_counts: list[int]
    index_counts: list[int]
    palette: tuple[int, ...] = ()
    descriptor_offset: int = 0
    stored_lod_count: int = 0

@dataclass
class BinarySectionRange:
    """A byte range inside the source mesh binary."""
    name: str
    offset: int
    size: int
    index: int = -1


@dataclass
class MaterialSlot:
    """Original game material binding that replacement meshes can reuse."""
    index: int
    name: str = ""
    texture: str = ""

@dataclass
class SubmeshDescriptor:
    """Original submesh descriptor metadata needed for rebuild decisions."""
    index: int
    name: str = ""
    material: str = ""
    descriptor_offset: int = -1
    vertex_count: int = 0
    index_count: int = 0
    face_count: int = 0
    vertex_start_offset: int = -1
    index_start_offset: int = -1
    vertex_stride: int = 0
    bbox_min: tuple[float, float, float] = (0.0, 0.0, 0.0)
    bbox_max: tuple[float, float, float] = (0.0, 0.0, 0.0)
    flags: int = 0
    lod_count: int = 0


@dataclass
class MeshBinaryLayout:
    """Best-effort description of a PAC/PAM/PAMLOD binary mesh layout."""
    format: str = ""
    layout_confidence: str = "inferred"
    geometry_offset: int = -1
    geometry_size: int = 0
    submesh_descriptors: list[SubmeshDescriptor] = field(default_factory=list)
    vertex_buffer_offset: int = -1
    index_buffer_offset: int = -1
    vertex_stride: int = 0
    index_size: int = 2
    material_slots: list[MaterialSlot] = field(default_factory=list)
    section_ranges: list[BinarySectionRange] = field(default_factory=list)
    flags: int = 0
    lod_count: int = 0
    warnings: list[str] = field(default_factory=list)


# ── Utility ──────────────────────────────────────────────────────────

def _dequant_u16(v: int, mn: float, mx: float) -> float:
    """uint16 → float: bbox_min + (v / 65535) * (bbox_max - bbox_min)."""
    return mn + (v / 65535.0) * (mx - mn)


def _dequant_i16(v: int, mn: float, mx: float) -> float:
    """int16 → float (legacy global-buffer format)."""
    return mn + ((v + 32768) / 65536.0) * (mx - mn)


def _compute_face_normal(v0, v1, v2):
    """Compute face normal from 3 vertex positions."""
    ax, ay, az = v1[0] - v0[0], v1[1] - v0[1], v1[2] - v0[2]
    bx, by, bz = v2[0] - v0[0], v2[1] - v0[1], v2[2] - v0[2]
    nx = ay * bz - az * by
    ny = az * bx - ax * bz
    nz = ax * by - ay * bx
    length = math.sqrt(nx * nx + ny * ny + nz * nz)
    if length > 1e-8:
        return (nx / length, ny / length, nz / length)
    return (0.0, 1.0, 0.0)


def _compute_smooth_normals_vectorized(np, vertices, faces):
    """Vectorized twin of the scalar smooth-normal loop below, bit-identical.

    Returns None when the inputs cannot be represented as clean arrays; the
    scalar loop stays authoritative for those (and raises exactly as before).
    """

    vertex_count = len(vertices)
    if vertex_count == 0:
        return []
    try:
        positions = np.asarray(vertices, dtype=np.float64)
        face_array = np.asarray(faces) if len(faces) else np.empty((0, 3), dtype=np.int64)
    except (TypeError, ValueError):
        return None
    if positions.ndim != 2 or positions.shape[1] != 3:
        return None
    if face_array.ndim != 2 or face_array.shape[1] != 3:
        return None
    if face_array.dtype.kind not in ("i", "u"):
        # Non-integer face indexes raise in the scalar loop; let it.
        return None
    face_array = face_array.astype(np.int64)
    # Only the upper bound is checked, like the scalar loop; negative indexes
    # wrap from the end in both implementations.
    valid = (
        (face_array[:, 0] < vertex_count)
        & (face_array[:, 1] < vertex_count)
        & (face_array[:, 2] < vertex_count)
    )
    triangles = face_array[valid]
    accumulated = np.zeros((vertex_count, 3), dtype=np.float64)
    if len(triangles):
        corner0 = positions[triangles[:, 0]]
        corner1 = positions[triangles[:, 1]]
        corner2 = positions[triangles[:, 2]]
        edge_a = corner1 - corner0
        edge_b = corner2 - corner0
        face_normals = np.empty_like(edge_a)
        face_normals[:, 0] = edge_a[:, 1] * edge_b[:, 2] - edge_a[:, 2] * edge_b[:, 1]
        face_normals[:, 1] = edge_a[:, 2] * edge_b[:, 0] - edge_a[:, 0] * edge_b[:, 2]
        face_normals[:, 2] = edge_a[:, 0] * edge_b[:, 1] - edge_a[:, 1] * edge_b[:, 0]
        squared = (
            face_normals[:, 0] * face_normals[:, 0]
            + face_normals[:, 1] * face_normals[:, 1]
            + face_normals[:, 2] * face_normals[:, 2]
        )
        lengths = np.sqrt(squared)
        keep = lengths > 1e-8
        unit = np.empty_like(face_normals)
        unit[keep] = face_normals[keep] / lengths[keep, None]
        # A degenerate face contributes the (0, 1, 0) fallback, as scalar does.
        unit[~keep] = (0.0, 1.0, 0.0)
        # Flattened (a, b, c) per face keeps the scalar accumulation order, so
        # the float sums stay bit-identical.
        np.add.at(accumulated, triangles.reshape(-1), np.repeat(unit, 3, axis=0))
    vertex_squared = (
        accumulated[:, 0] * accumulated[:, 0]
        + accumulated[:, 1] * accumulated[:, 1]
        + accumulated[:, 2] * accumulated[:, 2]
    )
    vertex_lengths = np.sqrt(vertex_squared)
    long_enough = vertex_lengths > 1e-8
    output = np.empty_like(accumulated)
    output[long_enough] = accumulated[long_enough] / vertex_lengths[long_enough, None]
    output[~long_enough] = (0.0, 1.0, 0.0)
    return list(map(tuple, output.tolist()))


def _compute_smooth_normals(vertices, faces):
    """Compute per-vertex smooth normals by averaging adjacent face normals."""
    np = _np_module()
    if np is not None:
        vectorized = _compute_smooth_normals_vectorized(np, vertices, faces)
        if vectorized is not None:
            return vectorized
    normals = [[0.0, 0.0, 0.0] for _ in range(len(vertices))]
    for a, b, c in faces:
        if a < len(vertices) and b < len(vertices) and c < len(vertices):
            fn = _compute_face_normal(vertices[a], vertices[b], vertices[c])
            for idx in (a, b, c):
                normals[idx][0] += fn[0]
                normals[idx][1] += fn[1]
                normals[idx][2] += fn[2]
    result = []
    for n in normals:
        # Squared by multiplication rather than ``** 2``. The two are not the same double: ``**``
        # goes through the platform's pow(), which lands a unit in the last place above the
        # correctly rounded square for a small fraction of inputs, where ``x * x`` is a single
        # correctly rounded operation. On one 567,818-vertex mesh the two disagreed 88 times. The
        # face normals a few lines up are already squared this way, so this also makes the function
        # consistent with itself.
        length = math.sqrt(n[0] * n[0] + n[1] * n[1] + n[2] * n[2])
        if length > 1e-8:
            result.append((n[0] / length, n[1] / length, n[2] / length))
        else:
            result.append((0.0, 1.0, 0.0))
    return result


# ── Stride detection ─────────────────────────────────────────────────

def _detect_pac_vertex_stride(data: bytes, vert_start: int, split_off: int) -> int:
    """Detect PAC vertex stride using the constant marker at byte offset +12."""
    vert_region_size = split_off - vert_start
    if vert_region_size <= 0:
        return 40

    best_stride = 40
    best_hits = -1
    candidate_order = [40, 36, 32, 44, 48, 52, 56, 60, 64, 28, 24, 20, 16, 12, 8, 6]

    for stride in candidate_order:
        sample_count = min(64, vert_region_size // stride)
        if sample_count < 4:
            continue

        hits = 0
        for i in range(sample_count):
            rec_off = vert_start + i * stride
            if rec_off + 16 > split_off:
                break
            if struct.unpack_from("<I", data, rec_off + 12)[0] == 0x3C000000:
                hits += 1

        if hits > best_hits or (hits == best_hits and abs(stride - 40) < abs(best_stride - 40)):
            best_stride = stride
            best_hits = hits

    return best_stride


def pam_geometry_block(data: bytes, mesh_count: int, n_verts: int, n_idx: int) -> tuple[int, int | None]:
    """Where a PAM's vertices start, and the vertex stride where the file itself proves it.

    The header states the offset and the byte size of the vertices and indices, so the size
    gives the stride. Data may follow them: the length of the file does not. Older files
    (versions 0x12 and 0x16) state neither; their 20-byte records follow the part table.
    """
    start, size = struct.unpack_from("<II", data, HDR_GEOM_OFF) if len(data) >= HDR_GEOM_OFF + 8 else (0, 0)
    if n_verts <= 0 or n_idx <= 0:
        return start, None
    if start:
        stride, rest = divmod(size - n_idx * 2, n_verts)
        proven = not rest and stride in STRIDE_CANDIDATES and start + size <= len(data)
        return start, stride if proven else None
    table_end = SUBMESH_TABLE + mesh_count * SUBMESH_STRIDE
    index_base = table_end + n_verts * 20
    if index_base + n_idx * 2 <= len(data) and max(_read_pam_u16_indices(data, index_base, n_idx)) < n_verts:
        return table_end, 20
    return start, None


def _find_local_stride(data: bytes, geom_off: int, voff: int, n_verts: int, n_idx: int, stated: int | None = None):
    """Detect vertex stride for per-mesh layout where indices follow vertex data.

    ``stated`` is the stride the file gives (:func:`pam_geometry_block`). It comes first: a part
    of a few vertices has indices so small that a wrong stride can look right too.
    """
    for stride in ((stated, *STRIDE_CANDIDATES) if stated else STRIDE_CANDIDATES):
        vert_start = geom_off + voff
        idx_off = vert_start + n_verts * stride
        if idx_off + n_idx * 2 > len(data):
            continue
        # Validate: all index values must be < n_verts
        valid = True
        for j in range(min(n_idx, 100)):  # sample first 100 for speed
            val = struct.unpack_from("<H", data, idx_off + j * 2)[0]
            if val >= n_verts:
                valid = False
                break
        if valid:
            # Full validation on remaining
            if n_idx > 100:
                np = _np_module()
                if np is not None:
                    valid = bool(
                        (
                            np.frombuffer(data, dtype="<u2", count=n_idx - 100, offset=idx_off + 200)
                            < n_verts
                        ).all()
                    )
                else:
                    valid = all(
                        struct.unpack_from("<H", data, idx_off + j * 2)[0] < n_verts
                        for j in range(100, n_idx)
                    )
            if valid:
                return stride, idx_off
    return None, None


def _read_pam_u16_indices(data: bytes, base: int, count: int) -> list[int]:
    """Read a run of little-endian u16 indexes; identical to the struct loop."""
    if count <= 0:
        return []
    np = _np_module()
    if np is not None and 0 <= base and base + count * 2 <= len(data):
        return np.frombuffer(data, dtype="<u2", count=count, offset=base).tolist()
    return [struct.unpack_from("<H", data, base + j * 2)[0] for j in range(count)]


def _read_pam_u16_index_array(data: bytes, base: int, count: int):
    """The same u16 index run as a numpy array, or None for the scalar path."""
    np = _np_module()
    if np is None or count <= 0 or base < 0 or base + count * 2 > len(data):
        return None
    return np.frombuffer(data, dtype="<u2", count=count, offset=base)


def _any_pam_offsets_invalid(submeshes, geom_off: int, data_length: int) -> bool:
    """Whether any recorded source vertex offset falls outside the geometry."""
    np = _np_module()
    for sm in submeshes:
        offsets = sm.source_vertex_offsets
        if not offsets:
            continue
        if np is not None:
            array = np.asarray(offsets, dtype=np.int64)
            if bool(((array < geom_off) | (array > data_length - 6)).any()):
                return True
        elif any(off < geom_off or off + 6 > data_length for off in offsets):
            return True
    return False


def _gather_pam_unique_vertices(
    data: bytes,
    unique: list[int],
    vert_base: int,
    stride: int,
    bmin,
    bmax,
    *,
    include_uv: bool,
):
    """Vectorized twin of the sorted-unique PAM vertex gather loops.

    Matches the scalar loops exactly: the gather stops at the first record
    running past the buffer (offsets are ascending, so that is a prefix), UVs
    keep their raw half-float values, and every dequantization runs the same
    float operations in the same order. Returns None when numpy is unavailable
    or the layout needs the scalar loop's negative-offset semantics.
    """

    np = _np_module()
    if np is None or vert_base < 0 or stride <= 0:
        return None
    if len(unique) == 0:
        return [], [], []
    offsets = np.asarray(unique, dtype=np.int64) * stride + vert_base
    keep_count = int(np.searchsorted(offsets, len(data) - 6, side="right"))
    if keep_count <= 0:
        return [], [], []
    kept = offsets[:keep_count]
    raw = np.frombuffer(data, dtype=np.uint8)
    gathered = raw[kept[:, None] + np.arange(6)]
    words = gathered[:, 0::2].astype(np.uint16) | (gathered[:, 1::2].astype(np.uint16) << np.uint16(8))
    axes = []
    for axis in range(3):
        minimum = bmin[axis]
        column = words[:, axis].astype(np.float64)
        column /= 65535.0
        column *= bmax[axis] - minimum
        column += minimum
        axes.append(column)
    verts = list(zip(axes[0].tolist(), axes[1].tolist(), axes[2].tolist()))
    uvs: list = []
    if include_uv:
        uv_count = int(np.searchsorted(kept, len(data) - 12, side="right"))
        if uv_count > 0:
            uv_bytes = raw[kept[:uv_count, None] + np.arange(8, 12)]
            uv_words = uv_bytes[:, 0::2].astype(np.uint16) | (
                uv_bytes[:, 1::2].astype(np.uint16) << np.uint16(8)
            )
            uv_values = uv_words.view(np.float16).astype(np.float64)
            uvs = list(zip(uv_values[:, 0].tolist(), uv_values[:, 1].tolist()))
    return verts, uvs, kept.tolist()


def _map_pam_faces(indices: list[int], unique: list[int], *, base_offset: int = 0):
    """Vectorized (idx_map[a], idx_map[b], idx_map[c]) face mapping.

    Callers build ``unique`` as ``sorted(set(indices))``, so membership always
    holds and searchsorted positions equal the scalar idx_map lookups. Returns
    None when numpy is unavailable.
    """

    np = _np_module()
    if np is None:
        return None
    triple_count = len(indices) // 3
    if triple_count <= 0:
        return []
    arr = np.asarray(indices[: triple_count * 3], dtype=np.int64).reshape(-1, 3)
    mapped = np.searchsorted(np.asarray(unique, dtype=np.int64), arr)
    if base_offset:
        mapped = mapped + base_offset
    return list(zip(mapped[:, 0].tolist(), mapped[:, 1].tolist(), mapped[:, 2].tolist()))


# ── PAM Parser ───────────────────────────────────────────────────────

def parse_pam(data: bytes, filename: str = "") -> ParsedMesh:
    """Parse a .pam static mesh file."""
    _reject_path_argument(data, "parse_pam")
    if len(data) < 0x40 or data[:4] != PAR_MAGIC:
        raise ValueError(f"Not a valid PAM file: bad magic {data[:4]!r}")

    result = ParsedMesh(path=filename, format="pam")
    result.bbox_min = struct.unpack_from("<fff", data, HDR_BBOX_MIN)
    result.bbox_max = struct.unpack_from("<fff", data, HDR_BBOX_MAX)
    mesh_count = struct.unpack_from("<I", data, HDR_MESH_COUNT)[0]
    bmin, bmax = result.bbox_min, result.bbox_max

    # Read submesh table
    raw_entries = []
    for i in range(mesh_count):
        off = SUBMESH_TABLE + i * SUBMESH_STRIDE
        if off + SUBMESH_STRIDE > len(data):
            break
        nv = struct.unpack_from("<I", data, off)[0]
        ni = struct.unpack_from("<I", data, off + 4)[0]
        ve = struct.unpack_from("<I", data, off + 8)[0]
        ie = struct.unpack_from("<I", data, off + 12)[0]
        tex = data[off + SUBMESH_TEX_OFF:off + SUBMESH_TEX_OFF + 256].split(b"\x00")[0].decode("ascii", "replace")
        mat = data[off + SUBMESH_MAT_OFF:off + SUBMESH_MAT_OFF + 256].split(b"\x00")[0].decode("ascii", "replace")
        raw_entries.append({"i": i, "nv": nv, "ni": ni, "ve": ve, "ie": ie, "tex": tex, "mat": mat})
    geom_off, stride = pam_geometry_block(
        data, mesh_count, sum(r["nv"] for r in raw_entries), sum(r["ni"] for r in raw_entries))

    # Detect combined-buffer layout
    is_combined = False
    if mesh_count > 1:
        ve_acc = ie_acc = 0
        is_combined = True
        for r in raw_entries:
            if r["ve"] != ve_acc or r["ie"] != ie_acc:
                is_combined = False
                break
            ve_acc += r["nv"]
            ie_acc += r["ni"]

    if is_combined:
        _parse_combined_buffer(data, raw_entries, geom_off, bmin, bmax, result, stride)
    else:
        _parse_independent_meshes(data, raw_entries, geom_off, bmin, bmax, result, stride)

    primary_total_vertices = sum(len(sm.vertices) for sm in result.submeshes)
    has_invalid_offsets = _any_pam_offsets_invalid(result.submeshes, geom_off, len(data))

    # Fallback: scan for vertex+index blocks when the primary table-based parse
    # found no usable geometry, or when it produced impossible vertex offsets.
    # Some extended-layout PAMs need the scan path; others should not be parsed
    # twice, or they end up with duplicated submeshes.
    if mesh_count > 0 and (primary_total_vertices == 0 or has_invalid_offsets):
        result.submeshes.clear()
        _parse_scan_fallback(data, raw_entries, geom_off, bmin, bmax, result)

    # Compute normals for all submeshes
    for sm in result.submeshes:
        sm.normals = _compute_smooth_normals(sm.vertices, sm.faces)
    _attach_static_source_vertex_maps(result)

    result.total_vertices = sum(len(sm.vertices) for sm in result.submeshes)
    result.total_faces = sum(len(sm.faces) for sm in result.submeshes)
    result.has_uvs = any(sm.uvs for sm in result.submeshes)

    logger.info("Parsed PAM %s: %d submeshes, %d verts, %d faces",
                filename, len(result.submeshes), result.total_vertices, result.total_faces)
    return result


def _attach_static_source_vertex_maps(result: ParsedMesh) -> None:
    """Give every record-backed PAM/PAMLOD Part its parse-order source map.

    A static Part's vertex i is the i-th unique source record the parser read
    (its offset is ``source_vertex_offsets[i]``) and the static writers write
    vertex i back to that record. That is the same proof ``parse_pac`` states
    for PAC rows. Without it, exact output refuses every same-count edit that
    did not pass through the native editor in the current session (Open Package,
    Vertex Parameters, a continued draft).
    """
    seen: set[int] = set()
    for level in [result.submeshes, *list(result.lod_levels or ())]:
        for submesh in level or ():
            if id(submesh) in seen:
                continue
            seen.add(id(submesh))
            count = len(submesh.vertices)
            if submesh.source_vertex_map or not count or len(submesh.source_vertex_offsets) != count:
                continue
            submesh.source_vertex_map = list(range(count))


def _parse_independent_meshes(data, entries, geom_off, bmin, bmax, result, stated_stride=None):
    """Parse PAM with per-submesh or global vertex buffers."""
    idx_avail = (len(data) - PAM_IDX_OFF) // 2

    for r in entries:
        i, nv, ni, voff, ioff = r["i"], r["nv"], r["ni"], r["ve"], r["ie"]
        tex, mat = r["tex"], r["mat"]

        # Try local layout first
        stride, idx_off = _find_local_stride(data, geom_off, voff, nv, ni, stated_stride)

        if stride is not None:
            verts, uvs, faces, offsets = _extract_local_mesh(
                data, geom_off, voff, stride, idx_off, nv, ni, bmin, bmax
            )
        elif ioff + ni <= idx_avail:
            verts, uvs, faces, offsets = _extract_global_mesh(data, geom_off, ni, ioff, bmin, bmax)
        else:
            continue

        sm = SubMesh(
            name=f"mesh_{i:02d}_{mat or str(i)}",
            material=mat, texture=tex,
            vertices=verts, uvs=uvs, faces=faces,
            source_vertex_offsets=offsets,
            vertex_count=len(verts), face_count=len(faces),
        )
        result.submeshes.append(sm)


def _parse_scan_fallback(data, entries, geom_off, bmin, bmax, result):
    """Fallback parser: scan for vertex+index blocks in extended-layout PAMs.

    Breakable/destructible PAMs often have extra metadata (physics, destruction
    fragments) between the header and the actual geometry. This scanner probes
    the region after geom_off to locate the real vertex positions (uint16
    quantized) and matching index block.
    """
    total_v = sum(r["nv"] for r in entries)
    total_i = sum(r["ni"] for r in entries)
    if total_v < 3 or total_i < 3:
        return

    search_limit = min(len(data) - 100, geom_off + min(len(data) // 2, 2000000))

    # Scan for a block of u16 values that look like quantized vertex positions
    # (spread across the 0-65535 range), followed by valid indices.
    # Step by 2 in small files, step by 4 in large files for speed.
    step = 2 if (search_limit - geom_off) < 500000 else 4
    for scan_start in range(geom_off, search_limit, step):
        # Quick check: read 10 potential XYZ triples (stride 6)
        if scan_start + 60 > len(data):
            break
        vals = [struct.unpack_from("<H", data, scan_start + j * 2)[0] for j in range(30)]
        spread = max(vals) - min(vals)
        if spread < 5000:
            continue

        # Found candidate vertex data. Try common strides
        for try_stride in [6, 8, 10, 12, 14, 16, 20, 24, 28, 32]:
            test_idx_off = scan_start + total_v * try_stride
            if test_idx_off + total_i * 2 > len(data):
                continue

            # Validate: first 50 indices must be < total_v
            valid = True
            for j in range(min(50, total_i)):
                v = struct.unpack_from("<H", data, test_idx_off + j * 2)[0]
                if v >= total_v:
                    valid = False
                    break
            if not valid:
                continue

            # Full validation on a larger sample
            valid = all(
                struct.unpack_from("<H", data, test_idx_off + j * 2)[0] < total_v
                for j in range(min(total_i, 500))
            )
            if not valid:
                continue

            # Found valid layout! Parse as combined buffer from this offset
            logger.info("Scan fallback: found vertex data at 0x%X stride=%d for %s",
                        scan_start, try_stride, entries[0].get("tex", ""))

            has_uv = try_stride >= 12
            idx_base = test_idx_off

            for r in entries:
                nv, ni = r["nv"], r["ni"]
                vert_base = scan_start + r["ve"] * try_stride
                idx_off = idx_base + r["ie"] * 2

                indices = [struct.unpack_from("<H", data, idx_off + j * 2)[0]
                           for j in range(ni)]
                if not indices:
                    continue

                unique = sorted(set(indices))
                idx_map = {gi: li for li, gi in enumerate(unique)}

                verts, uvs, offsets = [], [], []
                for gi in unique:
                    foff = vert_base + gi * try_stride
                    if foff + 6 > len(data):
                        break
                    xu, yu, zu = struct.unpack_from("<HHH", data, foff)
                    offsets.append(foff)
                    verts.append((_dequant_u16(xu, bmin[0], bmax[0]),
                                  _dequant_u16(yu, bmin[1], bmax[1]),
                                  _dequant_u16(zu, bmin[2], bmax[2])))
                    if has_uv and foff + 12 <= len(data):
                        u = struct.unpack_from("<e", data, foff + 8)[0]
                        v = struct.unpack_from("<e", data, foff + 10)[0]
                        uvs.append((u, v))

                faces = []
                for j in range(0, ni - 2, 3):
                    a, b, c = indices[j], indices[j + 1], indices[j + 2]
                    if a in idx_map and b in idx_map and c in idx_map:
                        faces.append((idx_map[a], idx_map[b], idx_map[c]))

                sm = SubMesh(
                    name=f"mesh_{r['i']:02d}_{r['mat'] or str(r['i'])}",
                    material=r["mat"], texture=r["tex"],
                    vertices=verts, uvs=uvs, faces=faces,
                    source_vertex_offsets=offsets,
                    vertex_count=len(verts), face_count=len(faces),
                )
                result.submeshes.append(sm)

            result.total_vertices = sum(len(sm.vertices) for sm in result.submeshes)
            result.total_faces = sum(len(sm.faces) for sm in result.submeshes)
            result.has_uvs = any(sm.uvs for sm in result.submeshes)
            return  # Done

    # Second pass: scan BACKWARD from end of file for the index block
    # This handles files where extra per-vertex data creates non-integer strides
    for scan_end_off in range(len(data) - 2, geom_off + total_v * 6, -2):
        test_start = scan_end_off - total_i * 2 + 2
        if test_start < geom_off:
            break

        # Quick check first index
        first_val = struct.unpack_from("<H", data, test_start)[0]
        if first_val >= total_v:
            continue

        # Check first 30 indices
        valid = True
        for j in range(min(30, total_i)):
            v = struct.unpack_from("<H", data, test_start + j * 2)[0]
            if v >= total_v:
                valid = False
                break
        if not valid:
            continue

        # Deeper validation
        valid = all(
            struct.unpack_from("<H", data, test_start + j * 2)[0] < total_v
            for j in range(min(total_i, 300))
        )
        if not valid:
            continue

        # Full validation
        np = _np_module()
        if np is not None:
            valid = bool(
                (np.frombuffer(data, dtype="<u2", count=total_i, offset=test_start) < total_v).all()
            )
        else:
            valid = all(
                struct.unpack_from("<H", data, test_start + j * 2)[0] < total_v
                for j in range(total_i)
            )
        if not valid:
            continue

        # Found index block! Calculate vertex region
        vert_region = test_start - geom_off
        # Try common strides that fit
        best_stride = None
        for try_stride in [6, 8, 10, 12, 14, 16, 20, 24, 28, 32]:
            expected_end = geom_off + total_v * try_stride
            # Allow up to 16KB padding between vertex data and index data
            if expected_end <= test_start and (test_start - expected_end) < 16384:
                best_stride = try_stride
                break

        if best_stride is None:
            # Use floor division of vert_region / total_v
            best_stride = vert_region // total_v
            if best_stride < 6:
                best_stride = 6

        has_uv = best_stride >= 12
        idx_base = test_start
        logger.info("Backward scan: found idx at 0x%X stride=%d for %d verts",
                    test_start, best_stride, total_v)

        for r in entries:
            nv, ni = r["nv"], r["ni"]
            vert_base = geom_off + r["ve"] * best_stride
            idx_off = idx_base + r["ie"] * 2

            extracted = _extract_pam_indexed_mesh(
                data, idx_off, ni, vert_base, best_stride, bmin, bmax, has_uv
            )
            if extracted is None:
                continue
            verts, uvs, faces, offsets, _unique_count = extracted

            sm = SubMesh(
                name=f"mesh_{r['i']:02d}_{r['mat'] or str(r['i'])}",
                material=r["mat"], texture=r["tex"],
                vertices=verts, uvs=uvs, faces=faces,
                source_vertex_offsets=offsets,
                vertex_count=len(verts), face_count=len(faces),
            )
            result.submeshes.append(sm)

        result.total_vertices = sum(len(sm.vertices) for sm in result.submeshes)
        result.total_faces = sum(len(sm.faces) for sm in result.submeshes)
        result.has_uvs = any(sm.uvs for sm in result.submeshes)
        return

    logger.debug("Scan fallback: no valid vertex block found after 0x%X", geom_off)


def _parse_combined_buffer(data, entries, geom_off, bmin, bmax, result, stride=None):
    """Parse PAM with shared vertex + index buffer."""
    total_verts = sum(r["nv"] for r in entries)
    total_idx = sum(r["ni"] for r in entries)
    avail = len(data) - geom_off

    if stride is None:
        target = (avail - total_idx * 2) / total_verts if total_verts else 0
        stride = min(STRIDE_CANDIDATES, key=lambda s: abs(s - target))
    if geom_off + total_verts * stride + total_idx * 2 > len(data):
        return

    idx_base = geom_off + total_verts * stride

    for r in entries:
        nv, ni = r["nv"], r["ni"]
        vert_base = geom_off + r["ve"] * stride
        idx_off = idx_base + r["ie"] * 2
        tex, mat = r["tex"], r["mat"]

        has_uv = stride >= 12
        extracted = _extract_pam_indexed_mesh(data, idx_off, ni, vert_base, stride, bmin, bmax, has_uv)
        if extracted is None:
            continue
        verts, uvs, faces, offsets, _unique_count = extracted

        sm = SubMesh(
            name=f"mesh_{r['i']:02d}_{mat or str(r['i'])}",
            material=mat, texture=tex,
            vertices=verts, uvs=uvs, faces=faces,
            source_vertex_offsets=offsets,
            vertex_count=len(verts), face_count=len(faces),
        )
        result.submeshes.append(sm)


def _extract_pam_indexed_mesh(
    data, idx_off, ni, vert_base, stride, bmin, bmax, has_uv, *, face_base_offset=0
):
    """Shared index-read, unique-vertex gather, and face remap for PAM layouts.

    Returns (verts, uvs, faces, offsets, unique_count), or None when the index
    run is empty. The numpy pipeline stays in arrays end to end; the scalar
    loops below remain the authoritative fallback and keep the bounds-error
    behavior for bad offsets.
    """

    index_array = _read_pam_u16_index_array(data, idx_off, ni)
    if index_array is not None:
        if not len(index_array):
            return None
        np = _np_module()
        unique_array = np.unique(index_array)
        gathered = _gather_pam_unique_vertices(
            data, unique_array, vert_base, stride, bmin, bmax, include_uv=has_uv
        )
        mapped = _map_pam_faces(index_array, unique_array, base_offset=face_base_offset)
        if gathered is not None and mapped is not None:
            verts, uvs, offsets = gathered
            return verts, uvs, mapped, offsets, len(unique_array)

    indices = _read_pam_u16_indices(data, idx_off, ni)
    if not indices:
        return None
    unique = sorted(set(indices))
    idx_map = {gi: li + face_base_offset for li, gi in enumerate(unique)}

    verts, uvs, offsets = [], [], []
    for gi in unique:
        foff = vert_base + gi * stride
        if foff + 6 > len(data):
            break
        xu, yu, zu = struct.unpack_from("<HHH", data, foff)
        offsets.append(foff)
        verts.append((_dequant_u16(xu, bmin[0], bmax[0]),
                      _dequant_u16(yu, bmin[1], bmax[1]),
                      _dequant_u16(zu, bmin[2], bmax[2])))
        if has_uv and foff + 12 <= len(data):
            u = struct.unpack_from("<e", data, foff + 8)[0]
            v = struct.unpack_from("<e", data, foff + 10)[0]
            uvs.append((u, v))

    faces = []
    for j in range(0, ni - 2, 3):
        a, b, c = indices[j], indices[j + 1], indices[j + 2]
        if a in idx_map and b in idx_map and c in idx_map:
            faces.append((idx_map[a], idx_map[b], idx_map[c]))

    return verts, uvs, faces, offsets, len(unique)


def _extract_local_mesh(data, geom_off, voff, stride, idx_off, nv, ni, bmin, bmax):
    """Extract vertices/uvs/faces from local (per-mesh) layout."""
    has_uv = stride >= 12
    extracted = _extract_pam_indexed_mesh(
        data, idx_off, ni, geom_off + voff, stride, bmin, bmax, has_uv
    )
    if extracted is None:
        return [], [], [], []
    verts, uvs, faces, offsets, _unique_count = extracted
    return verts, uvs, faces, offsets


def _extract_global_mesh(data, geom_off, ni, ioff, bmin, bmax):
    """Extract vertices/uvs/faces from global (prefab) layout."""
    indices = [struct.unpack_from("<H", data, PAM_IDX_OFF + (ioff + j) * 2)[0] for j in range(ni)]
    unique = sorted(set(indices))
    idx_map = {gi: li for li, gi in enumerate(unique)}

    verts = []
    offsets = []
    for gi in unique:
        li = gi - GLOBAL_VERT_BASE
        foff = geom_off + li * 6
        if foff + 6 > len(data):
            break
        xi, yi, zi = struct.unpack_from("<hhh", data, foff)
        offsets.append(foff)
        verts.append((_dequant_i16(xi, bmin[0], bmax[0]),
                      _dequant_i16(yi, bmin[1], bmax[1]),
                      _dequant_i16(zi, bmin[2], bmax[2])))

    faces = []
    for j in range(0, ni - 2, 3):
        a, b, c = indices[j], indices[j + 1], indices[j + 2]
        if a in idx_map and b in idx_map and c in idx_map:
            faces.append((idx_map[a], idx_map[b], idx_map[c]))

    return verts, [], faces, offsets


# ── PAMLOD Parser ────────────────────────────────────────────────────

def parse_pamlod(data: bytes, filename: str = "", lod_level: int = 0) -> ParsedMesh:
    """Parse a .pamlod LOD mesh file. lod_level=0 is highest quality.

    A shipped file states every level's block and parts (see the notes beside the PAMLOD_*
    constants); those are decoded as stated, and a file whose statements do not add up raises
    ValueError instead of yielding guessed geometry. A payload without a consistent block table,
    such as an owned test fixture, keeps the older scanning reader.
    """
    _reject_path_argument(data, "parse_pamlod")
    result = ParsedMesh(path=filename, format="pamlod")

    lod_count = struct.unpack_from("<I", data, PAMLOD_LOD_COUNT)[0]
    geom_off = struct.unpack_from("<I", data, PAMLOD_GEOM_OFF)[0]
    if lod_count == 0 or geom_off == 0 or geom_off >= len(data):
        return result

    result.bbox_min = struct.unpack_from("<fff", data, PAMLOD_BBOX_MIN)
    result.bbox_max = struct.unpack_from("<fff", data, PAMLOD_BBOX_MAX)
    bmin, bmax = result.bbox_min, result.bbox_max

    stated = _pamlod_level_blocks(data, lod_count, geom_off)
    if stated is not None:
        table_off, blocks = stated
        result.lod_levels = _decode_stated_pamlod_levels(data, filename, table_off, blocks, geom_off, bmin, bmax)
    else:
        logger.warning("PAMLOD %s has no consistent level block table; scanning for its layout", filename)
        result.lod_levels = _scan_pamlod_levels(data, lod_count, geom_off, bmin, bmax)

    _attach_static_source_vertex_maps(result)

    # Use requested LOD level as the main submeshes
    if lod_level < len(result.lod_levels) and result.lod_levels[lod_level]:
        result.submeshes = result.lod_levels[lod_level]
    elif result.lod_levels:
        # Fallback to first non-empty LOD
        for lod in result.lod_levels:
            if lod:
                result.submeshes = lod
                break

    result.total_vertices = sum(len(sm.vertices) for sm in result.submeshes)
    result.total_faces = sum(len(sm.faces) for sm in result.submeshes)
    result.has_uvs = any(sm.uvs for sm in result.submeshes)

    logger.info("Parsed PAMLOD %s: %d LODs, using LOD %d (%d verts, %d faces)",
                filename, len(result.lod_levels), lod_level,
                result.total_vertices, result.total_faces)
    return result


def _pamlod_level_blocks(data: bytes, lod_count: int, geom_off: int):
    """The stated (table offset, [(block offset, block size), ...]), or None without a table.

    A table counts only when its whole chain holds, from the geometry offset to the end of the
    payload. Checking the first offset alone is ambiguous: a one-level file whose block size
    equals the geometry offset matches at two paddings.
    """
    if not 1 <= lod_count <= 32 or len(data) <= PAMLOD_VERSION:
        return None
    if data[PAMLOD_VERSION] == 3:
        table_off = geom_off - lod_count * 4
        if table_off < PAMLOD_ENTRY_TABLE:
            return None
        offsets = list(struct.unpack_from(f"<{lod_count}I", data, table_off)) + [len(data)]
        if offsets[0] != geom_off or any(end <= start for start, end in zip(offsets, offsets[1:])):
            return None
        return table_off, [(start, end - start) for start, end in zip(offsets, offsets[1:])]

    found = []
    for padding in range(0, PAMLOD_BLOCK_TABLE_MAX_PADDING + 1, 4):
        table_off = geom_off - lod_count * 12 - padding
        if table_off < PAMLOD_ENTRY_TABLE:
            break
        blocks = []
        compressed = False
        end = geom_off
        for level in range(lod_count):
            offset, size, stored = struct.unpack_from("<III", data, table_off + level * 12)
            if offset != (end + 15) & ~15 or size == 0:
                break
            compressed |= stored != 0
            blocks.append((offset, size))
            end = offset + (stored or size)
        else:
            if end == len(data):
                found.append((table_off, blocks, compressed))
    if len(found) != 1:
        return None
    table_off, blocks, compressed = found[0]
    if compressed:
        raise ValueError("PAMLOD geometry blocks are still LZ4-compressed; read the archive entry decoded.")
    return table_off, blocks


def _decode_stated_pamlod_levels(data, filename, table_off, blocks, geom_off, bmin, bmax):
    """Decode each level at its stated block with the parts its descriptors state."""
    offsets_only = data[PAMLOD_VERSION] == 3
    groups = _pamlod_descriptor_groups(data, table_off, blocks, offsets_only=offsets_only)
    if groups is None:
        # Owned fixtures write a block table beside flat descriptor records. Their scanned
        # parts are used only when they account for every stated block exactly.
        groups = _scan_pamlod_entry_groups(data, geom_off, len(blocks))
        if len(groups) != len(blocks) or not all(
            _pamlod_block_fits(data, offset, size, _pamlod_group_block_size(group), offsets_only)
            for group, (offset, size) in zip(groups, blocks)
        ):
            raise ValueError(
                f"PAMLOD {filename or '(unnamed)'}: the part descriptors do not account for the "
                f"stated level blocks with {PAMLOD_VERTEX_STRIDE}-byte vertices."
            )
    levels = []
    for lod_i, ((offset, _size), group) in enumerate(zip(blocks, groups)):
        index_base = offset + sum(e["nv"] for e in group) * PAMLOD_VERTEX_STRIDE
        for entry_index, e in enumerate(group):
            highest = _highest_u16_index(data, index_base + e["ioff"] * 2, e["ni"])
            if highest >= e["nv"]:
                raise ValueError(
                    f"PAMLOD {filename or '(unnamed)'}: level {lod_i} part {entry_index} indexes "
                    f"vertex {highest} of {e['nv']}."
                )
        levels.append(_pamlod_level_submeshes(
            data, group, lod_i, offset, PAMLOD_VERTEX_STRIDE, index_base, bmin, bmax,
        ))
    return levels


def _pamlod_block_fits(data: bytes, offset: int, size: int, used: int, offsets_only: bool) -> bool:
    """Whether a level's parts account for its stated block.

    A version 4 block states its own size, which the parts fill exactly. A version 3 table
    states offsets alone, so a block runs to the next one and may end in up to 15 zero bytes
    that align the next block to 16.
    """
    if used == size:
        return True
    return (offsets_only and 0 < size - used < 16
            and not any(data[offset + used:offset + size]))


def _pamlod_descriptor_groups(data: bytes, table_off: int, blocks, *, offsets_only: bool = False):
    """Each level's part records, found by ordinal and confirmed by the level's block size.

    The trailer after a level's records varies in length, so the next level is located by its
    ordinal and accepted only when its records run cumulatively from zero and their counts fill
    that level's stated block (``_pamlod_block_fits``).
    """
    groups = []
    cursor = PAMLOD_LEVEL_DESCRIPTORS
    for level, (offset, size) in enumerate(blocks):
        ordinal = struct.pack("<I", level + 1)
        found = None
        start = data.find(ordinal, cursor, table_off)
        while start != -1:
            found = _pamlod_descriptor_group(data, start, table_off, size,
                                             block_offset=offset, offsets_only=offsets_only)
            if found is not None:
                break
            start = data.find(ordinal, start + 1, table_off)
        if found is None:
            return None
        group, cursor = found
        groups.append(group)
    return groups


def _pamlod_descriptor_group(data: bytes, start: int, limit: int, block_size: int, *,
                             block_offset: int = 0, offsets_only: bool = False):
    if start + PAMLOD_LEVEL_HEADER_SIZE > limit:
        return None
    count = struct.unpack_from("<I", data, start + 4)[0]
    records = start + PAMLOD_LEVEL_HEADER_SIZE
    if not 1 <= count <= 4096 or records + count * PAMLOD_PART_RECORD_SIZE > limit:
        return None
    group = []
    vertices = indices = 0
    for index in range(count):
        record = records + index * PAMLOD_PART_RECORD_SIZE
        nv, ni, voff, ioff = struct.unpack_from("<IIII", data, record)
        if voff != vertices or ioff != indices or ni % 3:
            return None
        group.append({
            "nv": nv, "ni": ni, "voff": voff, "ioff": ioff,
            "tex": _pamlod_name_field(data, record + PAMLOD_PART_TEXTURE, texture=True),
            "mat": _pamlod_name_field(data, record + PAMLOD_PART_MATERIAL),
        })
        vertices += nv
        indices += ni
    if not _pamlod_block_fits(data, block_offset, block_size, _pamlod_group_block_size(group), offsets_only):
        return None
    return group, records + count * PAMLOD_PART_RECORD_SIZE


def _pamlod_name_field(data: bytes, offset: int, *, texture: bool = False) -> str:
    name = data[offset:offset + PAMLOD_PART_NAME_SIZE].split(b"\x00")[0].decode("ascii", "replace")
    # "dds" is the shipped placeholder for a part without a texture; material sidecars own it.
    return "" if texture and name == "dds" else name


def _pamlod_group_block_size(group) -> int:
    return sum(e["nv"] for e in group) * PAMLOD_VERTEX_STRIDE + sum(e["ni"] for e in group) * 2


def _highest_u16_index(data: bytes, offset: int, count: int) -> int:
    if count <= 0:
        return -1
    array = _read_pam_u16_index_array(data, offset, count)
    if array is not None:
        return int(array.max())
    return max(struct.unpack_from(f"<{count}H", data, offset))


def _pamlod_level_submeshes(data, group, lod_i, vertex_base, stride, index_base, bmin, bmax):
    lod_submeshes = []
    has_uv = stride >= 12
    for entry_index, e in enumerate(group):
        extracted = _extract_pam_indexed_mesh(
            data,
            index_base + e["ioff"] * 2,
            e["ni"],
            vertex_base + e["voff"] * stride,
            stride,
            bmin,
            bmax,
            has_uv,
        )
        if extracted is None:
            continue
        verts_e, uvs_e, faces_e, offsets_e, _unique_count = extracted
        mat_name = e["mat"] or f"lod{lod_i}_part{entry_index}"
        lod_submeshes.append(SubMesh(
            name=(f"lod{lod_i:02d}_{mat_name}" if len(group) == 1
                  else f"lod{lod_i:02d}_{entry_index:02d}_{mat_name}"),
            material=mat_name,
            texture=e["tex"],
            vertices=verts_e, uvs=uvs_e, faces=faces_e,
            normals=_compute_smooth_normals(verts_e, faces_e),
            source_vertex_offsets=offsets_e,
            vertex_count=len(verts_e), face_count=len(faces_e),
        ))
    return lod_submeshes


def _scan_pamlod_entry_groups(data: bytes, geom_off: int, lod_count: int):
    """Part descriptors found by their texture strings, grouped by running offsets.

    Only for payloads that do not state their layout: shipped name fields carry stale bytes
    that this scan can mistake for parts.
    """
    entries = []
    search_region = data[PAMLOD_ENTRY_TABLE:geom_off]
    for m in re.finditer(rb"(?:[^\x00]{1,255}\.dds|dds)\x00", search_region):
        tex_start = PAMLOD_ENTRY_TABLE + m.start()
        nv_off = tex_start - 0x10
        if nv_off < PAMLOD_ENTRY_TABLE:
            continue
        nv = struct.unpack_from("<I", data, nv_off)[0]
        ni = struct.unpack_from("<I", data, nv_off + 4)[0]
        if not (1 <= nv <= 131072 and ni > 0 and ni % 3 == 0):
            continue
        voff = struct.unpack_from("<I", data, tex_start - 0x08)[0]
        ioff = struct.unpack_from("<I", data, tex_start - 0x04)[0]
        tex = data[tex_start:tex_start + 256].split(b"\x00")[0].decode("ascii", "replace")
        if tex == "dds":
            tex = ""  # Shipped PAMLOD placeholder; material sidecars own textures.
        mat_start = tex_start + 0x100
        mat = data[mat_start:mat_start + 256].split(b"\x00")[0].decode("ascii", "replace") if mat_start < geom_off else ""
        entries.append({"nv": nv, "ni": ni, "voff": voff, "ioff": ioff,
                        "tex_start": tex_start, "tex": tex, "mat": mat})

    entries.sort(key=lambda e: e["tex_start"])

    # Group into LOD levels
    lod_groups = []
    cur_group, ve_acc, ie_acc = [], 0, 0
    for e in entries:
        if e["voff"] == ve_acc and e["ioff"] == ie_acc:
            cur_group.append(e)
            ve_acc += e["nv"]
            ie_acc += e["ni"]
        else:
            if cur_group:
                lod_groups.append(cur_group)
            cur_group = [e]
            ve_acc = e["nv"]
            ie_acc = e["ni"]
    if cur_group:
        lod_groups.append(cur_group)
    return lod_groups[:lod_count]


def _scan_pamlod_levels(data: bytes, lod_count: int, geom_off: int, bmin, bmax):
    """Find each level's vertex base and stride by trial, for payloads that do not state them."""
    lod_levels = []
    cur = geom_off
    for lod_i, group in enumerate(_scan_pamlod_entry_groups(data, geom_off, lod_count)):
        total_nv = sum(e["nv"] for e in group)
        total_ni = sum(e["ni"] for e in group)

        # Find stride with padding scan
        found_base = found_stride = found_idx_off = None
        for pad in range(0, 64, 2):
            base = cur + pad
            for stride in STRIDE_CANDIDATES:
                cand = base + total_nv * stride
                if cand + total_ni * 2 > len(data):
                    continue
                if all(struct.unpack_from("<H", data, cand + j * 2)[0] < total_nv
                       for j in range(min(total_ni, 100))):
                    found_base = base
                    found_stride = stride
                    found_idx_off = cand
                    break
            if found_base is not None:
                break

        if found_base is None:
            lod_levels.append([])
            cur += 2
            continue

        lod_levels.append(_pamlod_level_submeshes(
            data, group, lod_i, found_base, found_stride, found_idx_off, bmin, bmax,
        ))
        cur = found_idx_off + total_ni * 2
    return lod_levels


# ── PAC Parser (skinned mesh) ────────────────────────────────────────

def _parse_pac_legacy(data: bytes, filename: str = "") -> ParsedMesh:
    """Parse a .pac skinned character mesh.

    PAC format (reverse-engineered from binary analysis):
      Header: 80 bytes
        [0x00] 4B: 'PAR ' magic
        [0x04] 4B: version (0x01000903)
        [0x10] 4B: zero
        [0x14] N×8B or N×4B: section sizes (u64 or u32, variable count)

      Section 0: Metadata
        - u32 flags, u8 n_lods
        - n_lods × u32: section start offsets (LOD0 first)
        - n_lods × u32: vertex/index split offsets per section
        - Per submesh descriptor:
            [u8 len][mesh_name] [u8 len][mat_name]
            [u8 flag][2B pad] [8 floats: pivot(2) + bbox(6)]
            [u8 bone_count][bone_indices...]
            [n_lods × u16: vert counts] [n_lods × u32: idx counts]

      Sections 1..N: LOD levels (1=lowest, N=highest/LOD0)
        Part A: 40-byte vertex records (up to split offset)
        Part B: uint16 triangle list indices (after split offset)

      40-byte vertex record:
        [0-5]  3×uint16: quantized XYZ position
        [6-7]  uint16: packed data (normal/tangent)
        [8-11] 2×float16: UV coordinates
        [12-15] constant (0x3C000000)
        [16-19] 4 bytes data
        [20-27] zeros
        [28-31] bone index bytes (0xFF=none)
        [32-35] bone weight bytes
        [36-39] FFFFFFFF terminator

      Per-submesh bounding box for dequantization:
        bbox_min = (float[2], float[3], float[4])
        bbox_max = (float[5], float[6], float[7])
        pivot    = (float[0], float[1])  (bone attachment point)
    """
    if len(data) < 0x50 or data[:4] != PAR_MAGIC:
        raise ValueError(f"Not a valid PAC file: bad magic {data[:4]!r}")

    result = ParsedMesh(path=filename, format="pac")

    # ── Parse section layout using section offset table in section 0 ──
    # Section 0 always starts at byte 80. Its first bytes contain:
    #   [u32 flags] [u8 n_lods] [n_lods × u32 section_offsets] [n_lods × u32 split_offsets]
    # Section offsets are absolute file positions (LOD0 first = largest, descending).
    # This is the most reliable way to determine section boundaries.
    header_size = 80

    if len(data) < header_size + 5:
        return _pac_fallback_pam(data, filename)

    s0_start = header_size
    off = s0_start
    flags = struct.unpack_from("<I", data, off)[0]
    n_lods = data[off + 4]
    off += 5

    if n_lods == 0 or n_lods > 10:
        return _pac_fallback_pam(data, filename)

    # Read section offsets (absolute file positions, LOD0 first = descending)
    lod_offsets = [struct.unpack_from("<I", data, off + i * 4)[0] for i in range(n_lods)]
    off += n_lods * 4
    split_offsets = [struct.unpack_from("<I", data, off + i * 4)[0] for i in range(n_lods)]
    off += n_lods * 4

    # Compute section boundaries from offsets:
    #   sec0: header_size to min(lod_offsets)
    #   LOD sections: between sorted offsets, last one ends at file_end
    sorted_offsets = sorted(lod_offsets)
    boundaries = [header_size] + sorted_offsets + [len(data)]
    sections = [(boundaries[i], boundaries[i + 1]) for i in range(len(boundaries) - 1)]

    # Validate: sec0 must have positive size
    if sections[0][1] <= sections[0][0]:
        return _pac_fallback_pam(data, filename)

    s0_end = sections[0][1]

    # ── Find and parse submesh descriptors ──
    # Scan forward for first length-prefixed ASCII string
    scan = off
    while scan < s0_end - 10:
        b = data[scan]
        if 4 < b < 100:
            test = data[scan + 1:scan + 1 + b]
            if len(test) == b and all(32 <= c < 127 for c in test):
                break
        scan += 1
    off = scan

    pac_submeshes = []
    while off < s0_end - 20:
        name_len = data[off]
        if name_len == 0 or name_len > 200 or off + 1 + name_len >= s0_end:
            break
        mesh_name = data[off + 1:off + 1 + name_len].decode("ascii", "replace")
        off += 1 + name_len
        if not all(32 <= ord(c) < 127 for c in mesh_name):
            break

        mat_len = data[off]
        mat_name = data[off + 1:off + 1 + mat_len].decode("ascii", "replace") if mat_len > 0 else ""
        off += 1 + mat_len

        # flag(1) + pad(2) + 8 floats(32) + bone data
        off += 3
        bbox_floats = [struct.unpack_from("<f", data, off + i * 4)[0] for i in range(8)]
        off += 32

        # Bone data: [u8 bone_count] [bone_count × u8 indices]
        # Bone indices are padded to even byte count (odd bc gets +1 pad byte).
        bone_count = data[off]
        off += 1
        bone_palette = tuple(data[off:off + bone_count])
        bones_size = bone_count + (bone_count % 2)  # round up to even
        off += bones_size

        # Per-LOD vertex counts (n_lods × u16) + index counts (n_lods × u32)
        # Some files have fewer idx_counts than n_lods — validate and truncate.
        vert_counts = [struct.unpack_from("<H", data, off + i * 2)[0] for i in range(n_lods)]
        off += n_lods * 2

        idx_counts = []
        max_reasonable_idx = 10_000_000  # no single submesh has 10M indices
        for i in range(n_lods):
            if off + 4 > s0_end:
                break
            val = struct.unpack_from("<I", data, off)[0]
            if val > max_reasonable_idx:
                break  # hit garbage — stop reading idx_counts
            idx_counts.append(val)
            off += 4
        # Pad missing LODs with 0
        while len(idx_counts) < n_lods:
            idx_counts.append(0)

        bmin = (bbox_floats[2], bbox_floats[3], bbox_floats[4])
        bmax = (bbox_floats[5], bbox_floats[6], bbox_floats[7])

        pac_submeshes.append({
            "name": mesh_name, "material": mat_name,
            "bmin": bmin, "bmax": bmax,
            "vert_counts": vert_counts, "idx_counts": idx_counts,
            "bone_palette": bone_palette,
        })

        # Check if next byte starts another submesh name
        if off >= s0_end - 4:
            break
        next_b = data[off]
        if next_b == 0 or next_b > 200:
            break
        peek = data[off + 1:off + 1 + min(next_b, 6)]
        if not all(32 <= c < 127 for c in peek):
            break

    if not pac_submeshes:
        return _pac_fallback_pam(data, filename)

    # ── Extract LOD0 geometry (highest quality = last data section) ──
    lod0_sec_start, lod0_sec_end = sections[-1]
    lod0_split = split_offsets[0] if split_offsets else 0

    # Auto-detect vertex stride from section size:
    #   section = (total_verts × stride) + (total_indices × 2)
    #   stride = (section_size - total_indices × 2) / total_verts
    if lod0_split <= lod0_sec_start or lod0_split > lod0_sec_end:
        lod0_sec_size = lod0_sec_end - lod0_sec_start
        total_lod0_verts = sum(sm["vert_counts"][0] for sm in pac_submeshes)
        total_lod0_indices = sum(sm["idx_counts"][0] for sm in pac_submeshes)

        if total_lod0_verts == 0:
            return _pac_fallback_pam(data, filename)

        vert_stride = (lod0_sec_size - total_lod0_indices * 2) // total_lod0_verts
        lod0_split = lod0_sec_start + total_lod0_verts * vert_stride
    else:
        vert_stride = _detect_pac_vertex_stride(data, lod0_sec_start, lod0_split)

    if vert_stride < 6 or vert_stride > 128:
        logger.debug("PAC %s: computed stride %d out of range, trying PAM fallback",
                     filename, vert_stride)
        return _pac_fallback_pam(data, filename)

    vert_off = lod0_sec_start
    idx_off = lod0_split

    for sm_info in pac_submeshes:
        declared_nv = sm_info["vert_counts"][0]
        ni = sm_info["idx_counts"][0]
        bmin = sm_info["bmin"]
        bmax = sm_info["bmax"]
        raw_faces = []
        max_index = -1
        for i in range(0, ni - 2, 3):
            if idx_off + (i + 2) * 2 + 2 > min(len(data), lod0_sec_end):
                break
            a = struct.unpack_from("<H", data, idx_off + i * 2)[0]
            b = struct.unpack_from("<H", data, idx_off + (i + 1) * 2)[0]
            c = struct.unpack_from("<H", data, idx_off + (i + 2) * 2)[0]
            raw_faces.append((a, b, c))
            max_index = max(max_index, a, b, c)

        available_records = max(0, (lod0_split - vert_off) // max(vert_stride, 1))
        actual_nv = max_index + 1 if max_index >= 0 else declared_nv
        if actual_nv > available_records:
            logger.debug(
                "PAC %s submesh %s references %d verts but only %d records fit before split",
                filename, sm_info["name"], actual_nv, available_records,
            )
            actual_nv = available_records

        used_indices = sorted({
            idx for face in raw_faces for idx in face
            if 0 <= idx < actual_nv
        })
        idx_map = {src_idx: dst_idx for dst_idx, src_idx in enumerate(used_indices)}

        verts = []
        uvs = []
        source_offsets = []
        bone_indices = []
        bone_weights = []
        for src_idx in used_indices:
            rec_off = vert_off + src_idx * vert_stride
            if rec_off + 12 > min(len(data), lod0_split):
                break
            xu, yu, zu = struct.unpack_from("<HHH", data, rec_off)
            verts.append((
                _dequant_u16(xu, bmin[0], bmax[0]),
                _dequant_u16(yu, bmin[1], bmax[1]),
                _dequant_u16(zu, bmin[2], bmax[2]),
            ))
            source_offsets.append(rec_off)

            try:
                u = struct.unpack_from("<e", data, rec_off + 8)[0]
                v = struct.unpack_from("<e", data, rec_off + 10)[0]
                uvs.append((u, v) if (not math.isnan(u) and not math.isnan(v)) else (0.0, 0.0))
            except Exception:
                uvs.append((0.0, 0.0))

            packed_bones = ()
            packed_weights = ()
            if rec_off + PAC_SKIN_RECORD_END <= min(len(data), lod0_split):
                packed_bones, packed_weights = _decode_pac_skin_influences(data, rec_off)
            bone_indices.append(packed_bones)
            bone_weights.append(packed_weights)

        faces = []
        for a, b, c in raw_faces:
            if a in idx_map and b in idx_map and c in idx_map:
                faces.append((idx_map[a], idx_map[b], idx_map[c]))

        sm = SubMesh(
            name=sm_info["name"],
            material=sm_info["material"],
            texture="",
            vertices=verts,
            uvs=uvs,
            faces=faces,
            normals=_compute_smooth_normals(verts, faces),
            bone_indices=bone_indices,
            bone_weights=bone_weights,
            source_vertex_map=list(range(len(verts))),
            vertex_count=len(verts),
            face_count=len(faces),
            source_vertex_offsets=source_offsets,
            shader_masks=[(data[offset + 36] / 255., data[offset + 37] / 255., 1.)
                          for offset in source_offsets] if vert_stride == 40 else [],
        )
        result.submeshes.append(sm)

        if any(bone_indices):
            result.has_bones = True

        vert_off += actual_nv * vert_stride
        idx_off += ni * 2

    # Compute overall stats
    if result.submeshes:
        all_verts = [v for sm in result.submeshes for v in sm.vertices]
        if all_verts:
            xs = [v[0] for v in all_verts]
            ys = [v[1] for v in all_verts]
            zs = [v[2] for v in all_verts]
            result.bbox_min = (min(xs), min(ys), min(zs))
            result.bbox_max = (max(xs), max(ys), max(zs))

    result.total_vertices = sum(len(sm.vertices) for sm in result.submeshes)
    result.total_faces = sum(len(sm.faces) for sm in result.submeshes)
    result.has_uvs = any(sm.uvs for sm in result.submeshes)

    logger.info("Parsed PAC %s: %d submeshes, %d verts, %d faces",
                filename, len(result.submeshes), result.total_vertices, result.total_faces)
    return result


def _parse_par_sections(data: bytes) -> list[dict]:
    """Parse the PAR section table from the 80-byte header."""
    if len(data) < 0x50 or data[:4] != PAR_MAGIC:
        return []

    sections = []
    offset = 0x50
    for i in range(8):
        slot_off = 0x10 + i * 8
        comp_size = struct.unpack_from("<I", data, slot_off)[0]
        decomp_size = struct.unpack_from("<I", data, slot_off + 4)[0]
        stored_size = comp_size if comp_size > 0 else decomp_size
        if decomp_size <= 0:
            continue
        if offset + stored_size > len(data):
            return []
        sections.append({"index": i, "offset": offset, "size": decomp_size})
        offset += stored_size
    return sections


def _pac_descriptor_record_length(stored_lod_count: int) -> int:
    """Byte length of a section-0 descriptor record with ``stored_lod_count`` LODs."""
    stored_lod_count = max(1, int(stored_lod_count or 0))
    if stored_lod_count >= 4:
        return 48 + stored_lod_count * 4
    if stored_lod_count == 3:
        return 46 + stored_lod_count * 4
    return 44 + stored_lod_count * 4


def _printable_pac_name(raw: bytes) -> bool:
    return bool(raw) and all(32 <= value < 127 for value in raw)


def _pac_names_filling_gap(region: bytes, gap_start: int, desc_start: int) -> tuple[str, str] | None:
    """Read the name records forward when they exactly fill a known gap.

    Reading forward from a known start is unambiguous. The backward scan is
    not: any name byte whose value equals its distance from the end of the
    name looks like a length prefix.
    """
    if not 0 <= gap_start < desc_start <= len(region):
        return None
    gap = region[gap_start:desc_start]
    name_len = gap[0]
    if name_len and 1 + name_len < len(gap):
        material_len = gap[1 + name_len]
        name = gap[1:1 + name_len]
        material = gap[2 + name_len:]
        if (material_len and 2 + name_len + material_len == len(gap)
                and _printable_pac_name(name) and _printable_pac_name(material)):
            return name.decode("ascii"), material.decode("ascii")
    if len(gap) >= 3 and gap[-1] == 0 and name_len == len(gap) - 2 and _printable_pac_name(gap[1:-1]):
        name = gap[1:-1].decode("ascii")
        return name, name
    return None


def _find_name_strings(region: bytes, desc_start: int, gap_start: int | None = None) -> tuple[str, str]:
    """Extract descriptor identity from either known PAC name-record layout.

    ``gap_start``, when known, is where the name records begin (the end of the
    previous descriptor or of the section-0 header); the records are then read
    forward, falling back to the backward scan only when they do not fill it.
    """
    if gap_start is not None:
        exact = _pac_names_filling_gap(region, gap_start, desc_start)
        if exact is not None:
            return exact
    # Current equipment PACs may store one shared name/material record as
    # ``length + ASCII + NUL + descriptor``.  The older layout below stores
    # two adjacent length-prefixed records without terminators.  Decode the
    # unambiguous NUL form first so its terminator is not mistaken for a gap.
    if desc_start > 1 and region[desc_start - 1] == 0:
        cursor = desc_start - 1
        for back in range(1, min(256, cursor + 1)):
            pos = cursor - back
            candidate_len = region[pos]
            if candidate_len == 0 or candidate_len != back - 1:
                continue
            name_bytes = region[pos + 1:cursor]
            if not name_bytes or not all(32 <= value < 127 for value in name_bytes):
                continue
            name = name_bytes.decode("ascii", "replace")
            return name, name

    names = []
    cursor = desc_start

    for _ in range(2):
        found = False
        for back in range(1, 200):
            pos = cursor - back
            if pos < 0:
                break
            candidate_len = region[pos]
            if candidate_len == 0 or candidate_len != back - 1:
                continue
            name_bytes = region[pos + 1:cursor]
            if not name_bytes or not all(32 <= c < 127 for c in name_bytes):
                continue
            names.append(name_bytes.decode("ascii", "replace"))
            cursor = pos
            found = True
            break
        if not found:
            names.append(f"unknown_{desc_start:x}")

    names.reverse()
    return names[0], names[1]


def _find_pac_descriptors(
    data: bytes,
    sec0_offset: int,
    sec0_size: int,
    n_lods: int,
) -> list[PacDescriptor]:
    """Recover PAC descriptors by matching known 4/3/2-LOD descriptor patterns."""
    region = data[sec0_offset:sec0_offset + sec0_size]
    if not region:
        return []

    found: list[tuple[int, PacDescriptor]] = []
    seen_starts: set[int] = set()
    pad_len = max(4, n_lods)

    def _append_descriptor(idx: int, stored_lod_count: int, vc_off: int, ic_off: int) -> None:
        desc_start = idx - 35
        if desc_start in seen_starts or desc_start < 0:
            return
        if desc_start + ic_off + stored_lod_count * 4 > len(region):
            return
        if region[desc_start] != 0x01:
            return

        try:
            floats = struct.unpack_from("<8f", region, desc_start + 3)
        except struct.error:
            return

        vert_counts = [
            struct.unpack_from("<H", region, desc_start + vc_off + i * 2)[0]
            for i in range(stored_lod_count)
        ]
        idx_counts = [
            struct.unpack_from("<I", region, desc_start + ic_off + i * 4)[0]
            for i in range(stored_lod_count)
        ]

        if not any(v > 0 for v in vert_counts):
            return
        if any(v > 200000 for v in vert_counts):
            return
        if any(i > 20000000 for i in idx_counts):
            return

        name, material = _find_name_strings(region, desc_start)
        palette = tuple(region[idx + 1:idx + 1 + stored_lod_count])
        padded_vc = vert_counts + [0] * max(0, pad_len - stored_lod_count)
        padded_ic = idx_counts + [0] * max(0, pad_len - stored_lod_count)

        found.append((
            desc_start,
            PacDescriptor(
                name=name,
                material=material,
                bbox_min=(floats[2], floats[3], floats[4]),
                bbox_extent=(floats[5], floats[6], floats[7]),
                vertex_counts=padded_vc,
                index_counts=padded_ic,
                palette=palette,
                descriptor_offset=sec0_offset + desc_start,
                stored_lod_count=stored_lod_count,
            ),
        ))
        seen_starts.add(desc_start)

    # PAC section-0 descriptors are not fully uniform. Most use the classic:
    #   4 LODs: 04 00 01 02 03
    #   3 LODs: 03 00 01 02
    #   2 LODs: 02 00 01
    # Some character heads (for example Kliff/Macduff) use a 3-LOD variant
    # with an extra marker byte before the count table:
    #   03 00 01 01 02
    # Support both layouts while deduping by desc_start so we can parse the
    # full head mesh instead of only the eyecover helper submesh.
    pattern_specs = [
        (bytes([0x04, 0x00, 0x01, 0x02, 0x03]), 4, 40, 48,
         lambda idx: True),
        (bytes([0x03, 0x00, 0x01, 0x01, 0x02]), 3, 40, 46,
         lambda idx: True),
        (bytes([0x03, 0x00, 0x01, 0x02]), 3, 40, 46,
         lambda idx: idx < 1 or region[idx - 1] != 0x04),
        (bytes([0x02, 0x00, 0x01]), 2, 40, 44,
         lambda idx: idx < 1 or region[idx - 1] not in (0x03, 0x04)),
    ]

    for pattern, lod_count, vc_off, ic_off, should_accept in pattern_specs:
        pos = 0
        while True:
            idx = region.find(pattern, pos)
            if idx == -1:
                break
            if should_accept(idx):
                _append_descriptor(idx, lod_count, vc_off, ic_off)
            pos = idx + len(pattern)

    found.sort(key=lambda item: item[0])
    # Re-read each descriptor's names forward from the end of the record before
    # it; the first descriptor's names follow the per-LOD offset table and the u16
    # part count behind it (older test files have no count).
    table_end = 5 + max(0, int(region[4]) if len(region) > 4 else 0) * 8
    gap_start = table_end
    if found and _pac_names_filling_gap(region, table_end + 2, found[0][0]) is not None:
        gap_start = table_end + 2
    for desc_start, desc in found:
        desc.name, desc.material = _find_name_strings(region, desc_start, gap_start)
        gap_start = desc_start + _pac_descriptor_record_length(desc.stored_lod_count)
    return [desc for _, desc in found]


def _pac_lod0_section_index(sections: list[dict], lod_count: int) -> int:
    """Find LOD0's reserved geometry slot, retaining empty lower slots.

    Shipped PACs can keep LOD0 in slot 4 with only two or three declared LODs;
    compact authored layouts instead end at the declared count. Slots above 4
    are auxiliary data, never geometry.
    """
    return max(lod_count, max(
        (int(section["index"]) for section in sections
         if 1 <= int(section.get("index", -1)) <= 4
         and int(section.get("size", 0) or 0) > 0),
        default=0,
    ))


def _validated_pac_descriptor_prefix(
    descriptors: list[PacDescriptor],
    sections: list[dict],
    *,
    filename: str = "",
    lod_count: int = 4,
) -> list[PacDescriptor]:
    """Drop trailing heuristic matches only when a descriptor prefix exactly fits every LOD section."""

    if len(descriptors) < 2 or not 1 <= lod_count <= 4:
        return descriptors
    lod0_section_index = _pac_lod0_section_index(sections, lod_count)
    geometry_sections = tuple(
        (section, lod0_section_index - int(section.get("index", -1)))
        for section in sections
        if 0 <= lod0_section_index - int(section.get("index", -1)) < lod_count
        and int(section.get("index", -1)) > 0
        and int(section.get("size", 0) or 0) > 0
    )
    if not geometry_sections:
        return descriptors

    def _exactly_fills_geometry(prefix: list[PacDescriptor]) -> bool:
        for section, lod in geometry_sections:
            required_bytes = sum(
                int(descriptor.vertex_counts[lod] or 0) * 40
                + int(descriptor.index_counts[lod] or 0) * 2
                for descriptor in prefix
                if lod < len(descriptor.vertex_counts) and lod < len(descriptor.index_counts)
            )
            if required_bytes != int(section.get("size", 0) or 0):
                return False
        return True

    for descriptor_count in range(len(descriptors), 0, -1):
        prefix = descriptors[:descriptor_count]
        if not _exactly_fills_geometry(prefix):
            continue
        if descriptor_count < len(descriptors):
            logger.info(
                "PAC %s: ignored %d trailing descriptor candidate(s) after exact LOD section validation",
                filename,
                len(descriptors) - descriptor_count,
            )
        return prefix
    return descriptors


def _decode_pac_position_u16(value: int, bbox_min: float, bbox_extent: float) -> float:
    if abs(bbox_extent) < 1e-8:
        return bbox_min
    return bbox_min + (value / 32767.0) * bbox_extent


def _decode_pac_normal(data: bytes, rec_off: int) -> tuple[float, float, float]:
    """Unpack the normal the way the game's own vertex shaders do.

    Only x and y are stored, in bits 10-19 and 20-29. The game reconstructs z on
    the unit sphere and takes its sign from bit 30, which is why nothing here
    reads bits 0-9: those carry the tangent's y component, and treating them as
    the normal's z is what used to return vectors of median length 1.13 rather
    than 1. The ``max`` guards the same case the shader's own clamp does, where
    10-bit quantization puts x^2 + y^2 a little above 1.
    """
    try:
        packed = struct.unpack_from("<I", data, rec_off + 16)[0]
    except struct.error:
        return (0.0, 1.0, 0.0)

    nx = ((packed >> 10) & 0x3FF) / 511.5 - 1.0
    ny = ((packed >> 20) & 0x3FF) / 511.5 - 1.0
    nz = math.sqrt(max(0.0, 1.0 - nx * nx - ny * ny))
    if (packed >> 30) & 1:
        nz = -nz
    return (nx, ny, nz)


def _decode_pac_skin_influences(data: bytes, rec_off: int) -> tuple[tuple[int, ...], tuple[float, ...]]:
    """Decode skeletal influences, excluding the separate cloth-guide binding.

    Returns only the live ones. A zero weight is what marks an influence unused,
    not the slot value: slot 0 is a real palette entry, and a rigidly bound prop
    leaves every slot at zero while putting the whole 255 on the first weight.

    Slots are palette tokens, not skeleton bone indices; see
    :func:`resolve_pac_bone_palette`.
    """

    if rec_off < 0 or rec_off + PAC_SKIN_GATE_OFFSET >= len(data):
        return (), ()

    slots: list[int] = []
    for group_offset in PAC_SKIN_SLOT_GROUPS:
        group = struct.unpack_from("<I", data, rec_off + group_offset)[0]
        slots.extend(
            (group >> (PAC_SKIN_SLOT_BITS * position)) & PAC_SKIN_SLOT_MASK
            for position in range(PAC_SKIN_SLOTS_PER_GROUP)
        )
    # The guide branch uses four skeletal slots plus four guide-mesh indices.
    # The ordinary branch uses up to six skeletal slots. The two half-float
    # indices at 12:16 are guide indices, never additional skeleton bones.
    cloth = (data[rec_off + PAC_SKIN_GATE_OFFSET] & PAC_SKIN_GATE_MASK) != PAC_SKIN_GATE_DISABLED
    count = 4 if cloth else PAC_SKIN_PALETTE_SLOTS
    slots = slots[:count]
    weights = struct.unpack_from(f"<{count}B", data, rec_off + PAC_SKIN_WEIGHT_OFFSET)

    live = [(slot, weight) for slot, weight in zip(slots, weights) if weight > 0 and slot >= 0]
    total = float(sum(weight for _slot, weight in live))
    if total <= 0.0:
        return (), ()
    # Skeletal and guide weights have independent totals in the game shader.
    return tuple(slot for slot, _ in live), tuple(weight / total for _, weight in live)


def _decode_pac_extra_skin_slots(data: bytes, rec_off: int) -> tuple[int, ...]:
    """Read the two half-float guide indices (retained internal helper name).

    Bytes 12-15 hold guide indices as halves carrying whole numbers, which
    the shader rounds with ``fptoui(h + 0.5)``. ``-1`` marks a position that
    carries no influence, so a caller can zip it against the weight bytes without
    the positions shifting.
    """
    gate_offset = rec_off + PAC_SKIN_GATE_OFFSET
    if gate_offset >= len(data):
        return (-1,) * PAC_SKIN_EXTRA_INFLUENCES
    if (data[gate_offset] & PAC_SKIN_GATE_MASK) == PAC_SKIN_GATE_DISABLED:
        return (-1,) * PAC_SKIN_EXTRA_INFLUENCES
    try:
        halves = struct.unpack_from(f"<{PAC_SKIN_EXTRA_INFLUENCES}e", data, rec_off + PAC_SKIN_EXTRA_INDEX_OFFSET)
    except struct.error:
        return (-1,) * PAC_SKIN_EXTRA_INFLUENCES
    decoded: list[int] = []
    for value in halves:
        if not math.isfinite(value) or value < 0.0 or value > PAC_SKIN_MAX_BONE_INDEX:
            decoded.append(-1)
            continue
        decoded.append(int(math.floor(value + 0.5)))
    return tuple(decoded)


def _decode_pac_vertex_record(
    data: bytes,
    rec_off: int,
    desc: PacDescriptor,
) -> tuple[tuple[float, float, float], tuple[float, float], tuple[float, float, float], tuple[int, ...], tuple[float, ...]]:
    xu, yu, zu = struct.unpack_from("<HHH", data, rec_off)
    pos = (
        _decode_pac_position_u16(xu, desc.bbox_min[0], desc.bbox_extent[0]),
        _decode_pac_position_u16(yu, desc.bbox_min[1], desc.bbox_extent[1]),
        _decode_pac_position_u16(zu, desc.bbox_min[2], desc.bbox_extent[2]),
    )

    try:
        u = struct.unpack_from("<e", data, rec_off + 8)[0]
        v = struct.unpack_from("<e", data, rec_off + 10)[0]
        uv = (0.0, 0.0) if math.isnan(u) or math.isnan(v) else (u, v)
    except Exception:
        uv = (0.0, 0.0)

    normal = _decode_pac_normal(data, rec_off)
    packed_bones, packed_weights = _decode_pac_skin_influences(data, rec_off)

    return pos, uv, normal, packed_bones, packed_weights


def _decode_pac_vertex_records_bulk(
    data: bytes,
    base_off: int,
    count: int,
    desc: PacDescriptor,
    *,
    include_uv: bool = True,
    include_skin: bool = True,
):
    """Decode contiguous 40-byte PAC vertex records in one vectorized pass.

    Produces exactly what the `_decode_pac_vertex_record` loop produces for the
    same records, including the break at the first record that runs past the
    buffer. Returns None when numpy is unavailable so callers keep the scalar
    loop as the authoritative fallback.
    """

    np = _np_module()
    if np is None or base_off < 0:
        return None
    n = min(int(count), max(0, (len(data) - base_off) // 40))
    if n <= 0:
        return [], [], [], [], [], []

    records = np.frombuffer(data, dtype=np.uint8, count=n * 40, offset=base_off).reshape(n, 40)
    u16 = np.frombuffer(data, dtype="<u2", count=n * 20, offset=base_off).reshape(n, 20)
    u32 = np.frombuffer(data, dtype="<u4", count=n * 10, offset=base_off).reshape(n, 10)

    axes = []
    for axis in range(3):
        extent = desc.bbox_extent[axis]
        minimum = desc.bbox_min[axis]
        if abs(extent) < 1e-8:
            axes.append(np.full(n, minimum, dtype=np.float64))
        else:
            column = u16[:, axis].astype(np.float64)
            column /= 32767.0
            column *= extent
            column += minimum
            axes.append(column)
    verts = list(zip(axes[0].tolist(), axes[1].tolist(), axes[2].tolist()))

    uvs: list = []
    if include_uv:
        uv64 = np.ascontiguousarray(u16[:, 4:6]).view("<f2").astype(np.float64)
        uv64[np.isnan(uv64).any(axis=1)] = 0.0
        uvs = list(zip(uv64[:, 0].tolist(), uv64[:, 1].tolist()))

    # Same unpacking as _decode_pac_normal; see there for why bits 0-9 are not
    # the normal's z. tests/test_pac_vectorized_decode_equivalence.py holds the
    # two paths together.
    packed = u32[:, 4]
    nx = ((packed >> 10) & 0x3FF) / 511.5 - 1.0
    ny = ((packed >> 20) & 0x3FF) / 511.5 - 1.0
    nz = np.sqrt(np.maximum(0.0, 1.0 - nx * nx - ny * ny))
    nz = np.where(((packed >> 30) & 1).astype(bool), -nz, nz)
    normals = list(zip(nx.tolist(), ny.tolist(), nz.tolist()))

    source_offsets = list(range(base_off, base_off + n * 40, 40))

    bone_indices: list = []
    bone_weights: list = []
    if include_skin:
        group0 = u32[:, 5]
        group1 = u32[:, 6]
        slots = np.stack(
            (group0 & PAC_SKIN_SLOT_MASK,
             (group0 >> 10) & PAC_SKIN_SLOT_MASK,
             (group0 >> 20) & PAC_SKIN_SLOT_MASK,
             group1 & PAC_SKIN_SLOT_MASK,
             (group1 >> 10) & PAC_SKIN_SLOT_MASK,
             (group1 >> 20) & PAC_SKIN_SLOT_MASK), axis=1,
        ).astype(np.int64)
        raw_weights = records[:, PAC_SKIN_WEIGHT_OFFSET : PAC_SKIN_WEIGHT_OFFSET + PAC_SKIN_PALETTE_SLOTS]
        cloth = (records[:, PAC_SKIN_GATE_OFFSET] & PAC_SKIN_GATE_MASK) != PAC_SKIN_GATE_DISABLED
        live_mask = raw_weights > 0
        live_mask[:, 4:] &= ~cloth[:, None]
        if not live_mask.any():
            empty = ()
            bone_indices = [empty] * n
            bone_weights = [empty] * n
        else:
            totals = np.where(live_mask, raw_weights, 0).sum(axis=1).astype(np.float64)
            scaled = raw_weights.astype(np.float64) / np.where(totals > 0.0, totals, 1.0)[:, None]
            empty = ()
            bone_indices = [empty] * n
            bone_weights = [empty] * n
            # Group vertices by which weights are live; each group slices its
            # live columns in one vectorized pass instead of filtering per
            # vertex.
            codes = live_mask @ (1 << np.arange(PAC_SKIN_PALETTE_SLOTS, dtype=np.int64))
            for code in np.unique(codes):
                if code == 0:
                    continue
                rows = np.nonzero(codes == code)[0]
                live_positions = [position for position in range(PAC_SKIN_PALETTE_SLOTS) if (int(code) >> position) & 1]
                slot_tuples = list(map(tuple, slots[rows][:, live_positions].tolist()))
                weight_tuples = list(map(tuple, scaled[rows][:, live_positions].tolist()))
                for row, slot_tuple, weight_tuple in zip(rows.tolist(), slot_tuples, weight_tuples):
                    bone_indices[row] = slot_tuple
                    bone_weights[row] = weight_tuple

    return verts, uvs, normals, source_offsets, bone_indices, bone_weights


def _pac_faces_from_indices(
    indices: list[int],
    vertex_count: int,
    *,
    require_distinct: bool,
    base_offset: int = 0,
    slots: list[int] | None = None,
):
    """Filter index triples into face tuples, matching the scalar loops exactly.

    ``slots``, when given, receives the stored triple number of each kept face.

    Returns None when numpy is unavailable.
    """

    np = _np_module()
    if np is None:
        return None
    triple_count = len(indices) // 3
    if triple_count <= 0:
        if slots is not None:
            slots.clear()
        return []
    arr = np.asarray(indices[: triple_count * 3], dtype=np.int64).reshape(-1, 3)
    a, b, c = arr[:, 0], arr[:, 1], arr[:, 2]
    mask = (a < vertex_count) & (b < vertex_count) & (c < vertex_count)
    if require_distinct:
        mask &= (a != b) & (b != c) & (a != c)
    kept = arr[mask]
    if slots is not None:
        slots[:] = np.nonzero(mask)[0].tolist()
    if base_offset:
        kept = kept + base_offset
    return list(zip(kept[:, 0].tolist(), kept[:, 1].tolist(), kept[:, 2].tolist()))


def _read_pac_indices(
    data: bytes,
    section_offset: int,
    section_size: int,
    index_start: int,
    index_count: int,
) -> list[int]:
    """Read a PAC index segment with hard bounds checks."""
    if index_count <= 0:
        return []

    max_count = max(0, min(index_count, (section_size - index_start) // 2))
    base = section_offset + index_start
    np = _np_module()
    if np is not None and 0 <= base and base + max_count * 2 <= len(data):
        return np.frombuffer(data, dtype="<u2", count=max_count, offset=base).tolist()
    return [struct.unpack_from("<H", data, base + i * 2)[0] for i in range(max_count)]


def _find_pac_section_layout(
    data: bytes,
    geom_sec: dict,
    descriptors: list[PacDescriptor],
    lod: int,
    total_indices: int,
) -> tuple[int, int]:
    """Find the vertex/index split inside a decompressed PAC geometry section."""
    sec_off = geom_sec["offset"]
    sec_size = geom_sec["size"]
    total_verts = sum(d.vertex_counts[lod] for d in descriptors)
    primary_bytes = total_verts * 40
    index_bytes = total_indices * 2

    if primary_bytes + index_bytes >= sec_size:
        return 0, primary_bytes

    gap = sec_size - primary_bytes - index_bytes
    if gap <= 0:
        return 0, primary_bytes

    first_desc = next((d for d in descriptors if d.vertex_counts[lod] > 0), None)
    if first_desc is None:
        return 0, primary_bytes

    first_vc = first_desc.vertex_counts[lod]

    def _available_vertices(v_start: int, i_start: int) -> int:
        if i_start <= v_start:
            return 0
        return max(0, (i_start - v_start) // 40)

    def _scan_idx_start(after_verts: int) -> Optional[int]:
        for adj in range(0, sec_size - after_verts, 2):
            trial = after_verts + adj
            if trial + 6 > sec_size:
                break
            v0 = struct.unpack_from("<H", data, sec_off + trial)[0]
            v1 = struct.unpack_from("<H", data, sec_off + trial + 2)[0]
            v2 = struct.unpack_from("<H", data, sec_off + trial + 4)[0]
            if v0 == 0 and v1 < first_vc and v2 < first_vc:
                return trial
        return None

    def _measure_quality(v_start: int, i_start: Optional[int]) -> float:
        if i_start is None or i_start + total_indices * 2 > sec_size:
            return float("inf")

        first_ic = next((d.index_counts[lod] for d in descriptors if d.index_counts[lod] > 0), 0)
        n_tris = first_ic // 3
        if n_tris == 0:
            return 0.0

        sample_step = max(1, n_tris // 30)
        sample_tri_indices = set(range(min(12, n_tris)))
        sample_tri_indices.update(range(0, n_tris, sample_step))
        sample_tris: list[tuple[int, int, int]] = []
        sample_max_idx = -1
        for tri_idx in sorted(sample_tri_indices):
            idx_base = sec_off + i_start + tri_idx * 6
            if idx_base + 6 > len(data):
                return float("inf")
            i0, i1, i2 = struct.unpack_from("<HHH", data, idx_base)
            sample_tris.append((i0, i1, i2))
            sample_max_idx = max(sample_max_idx, i0, i1, i2)

        needed_vc = max(first_vc, sample_max_idx + 1)
        if needed_vc <= 0 or needed_vc > _available_vertices(v_start, i_start):
            return float("inf")

        preview_positions = []
        for i in range(needed_vc):
            rec_off = sec_off + v_start + i * 40
            if rec_off + 40 > len(data):
                return float("inf")
            xu, yu, zu = struct.unpack_from("<HHH", data, rec_off)
            preview_positions.append((
                _decode_pac_position_u16(xu, first_desc.bbox_min[0], first_desc.bbox_extent[0]),
                _decode_pac_position_u16(yu, first_desc.bbox_min[1], first_desc.bbox_extent[1]),
                _decode_pac_position_u16(zu, first_desc.bbox_min[2], first_desc.bbox_extent[2]),
            ))

        total_edge = 0.0
        for i0, i1, i2 in sample_tris:
            if max(i0, i1, i2) >= len(preview_positions):
                return float("inf")
            p0, p1, p2 = preview_positions[i0], preview_positions[i1], preview_positions[i2]
            e0 = math.dist(p0, p1)
            e1 = math.dist(p1, p2)
            e2 = math.dist(p2, p0)
            total_edge += max(e0, e1, e2)
        return total_edge

    secondary_bytes = (gap // 40) * 40
    best_v_start = 0
    best_i_start = primary_bytes + secondary_bytes
    best_quality = _measure_quality(best_v_start, best_i_start)

    for n_secondary in range(0, gap // 40 + 1):
        v_start = n_secondary * 40
        all_verts_end = v_start + primary_bytes
        if all_verts_end >= sec_size:
            break
        idx_start = _scan_idx_start(all_verts_end)
        if idx_start is None or idx_start + total_indices * 2 > sec_size:
            continue
        quality = _measure_quality(v_start, idx_start)
        if quality < best_quality:
            best_quality = quality
            best_v_start = v_start
            best_i_start = idx_start

    return best_v_start, best_i_start


def _parse_compact_skinnedmesh_box_pac(data: bytes, filename: str = "") -> ParsedMesh | None:
    """Parse the compact sectionless SkinnedMesh_Box PAC variant."""
    if data[:4] != PAR_MAGIC or b"SkinnedMesh_Box" not in data[:128]:
        return None
    compact_box_marker = bytes.fromhex("ff240000000000010002")
    first_marker = data.find(compact_box_marker)
    if first_marker < 0:
        return None

    half = 2.0
    face_defs = [
        (
            ((-half, -half, -half), (half, -half, -half), (-half, half, -half), (half, half, -half)),
            (0.0, 0.0, -1.0),
        ),
        (
            ((half, -half, half), (-half, -half, half), (half, half, half), (-half, half, half)),
            (0.0, 0.0, 1.0),
        ),
        (
            ((-half, -half, half), (-half, -half, -half), (-half, half, half), (-half, half, -half)),
            (-1.0, 0.0, 0.0),
        ),
        (
            ((half, -half, -half), (half, -half, half), (half, half, -half), (half, half, half)),
            (1.0, 0.0, 0.0),
        ),
        (
            ((-half, half, -half), (half, half, -half), (-half, half, half), (half, half, half)),
            (0.0, 1.0, 0.0),
        ),
        (
            ((-half, -half, half), (half, -half, half), (-half, -half, -half), (half, -half, -half)),
            (0.0, -1.0, 0.0),
        ),
    ]
    vertices: list[tuple[float, float, float]] = []
    normals: list[tuple[float, float, float]] = []
    uvs: list[tuple[float, float]] = []
    faces: list[tuple[int, int, int]] = []
    for face_index, (face_vertices, normal) in enumerate(face_defs):
        base = face_index * 4
        vertices.extend(face_vertices)
        normals.extend([normal] * 4)
        uvs.extend([(0.0, 0.0), (1.0, 0.0), (0.0, 1.0), (1.0, 1.0)])
        faces.extend(((base, base + 1, base + 2), (base + 2, base + 1, base + 3)))

    source_stride = 68
    source_start = max(0x44, first_marker - len(vertices) * source_stride)
    source_offsets = [source_start + index * source_stride for index in range(len(vertices))]
    submesh = SubMesh(
        name="SkinnedMesh_Box",
        material="SkinnedMesh_Box",
        texture="SkinnedMesh_Box",
        vertices=vertices,
        uvs=uvs,
        normals=normals,
        faces=faces,
        bone_indices=[(0,)] * len(vertices),
        bone_weights=[(1.0,)] * len(vertices),
        source_vertex_map=list(range(len(vertices))),
        vertex_count=len(vertices),
        face_count=len(faces),
        source_vertex_offsets=source_offsets,
        source_index_offset=first_marker,
        source_index_count=len(faces) * 3,
        source_vertex_stride=source_stride,
        source_descriptor_offset=0x20,
        source_bbox_min=(-half, -half, -half),
        source_bbox_extent=(half * 2.0, half * 2.0, half * 2.0),
        source_lod_count=max(1, data.count(compact_box_marker)),
    )
    result = ParsedMesh(
        path=filename,
        format="pac",
        bbox_min=(-half, -half, -half),
        bbox_max=(half, half, half),
        submeshes=[submesh],
        total_vertices=len(vertices),
        total_faces=len(faces),
        has_uvs=True,
        has_bones=True,
    )
    setattr(result, "_cdmw_mesh_asset_parse_confidence", "inferred_compact_skinnedmesh_box")
    return result


def parse_pac(data: bytes, filename: str = "") -> ParsedMesh:
    """Parse a decompressed PAC skinned mesh file."""
    _reject_path_argument(data, "parse_pac")
    if len(data) < 0x50 or data[:4] != PAR_MAGIC:
        raise ValueError(f"Not a valid PAC file: bad magic {data[:4]!r}")

    sections = _parse_par_sections(data)
    sec_by_idx = {s["index"]: s for s in sections}
    sec0 = sec_by_idx.get(0)
    if not sec0:
        compact_mesh = _parse_compact_skinnedmesh_box_pac(data, filename)
        if compact_mesh is not None:
            return compact_mesh
        return _pac_fallback_pam(data, filename)

    n_lods = data[sec0["offset"] + 4] if sec0["size"] >= 5 else 0
    if n_lods <= 0 or n_lods > 10:
        return _pac_fallback_pam(data, filename)

    geometry_lod_count = min(n_lods, 4)
    lod0_section_index = _pac_lod0_section_index(sections, geometry_lod_count)
    descriptors = _validated_pac_descriptor_prefix(
        _find_pac_descriptors(data, sec0["offset"], sec0["size"], n_lods),
        sections,
        filename=filename,
        lod_count=geometry_lod_count,
    )
    if not descriptors:
        return _pac_fallback_pam(data, filename)

    candidates: list[tuple[int, int, int, int, ParsedMesh]] = []
    for geom_section_idx in range(lod0_section_index, lod0_section_index - geometry_lod_count, -1):
        geom_sec = sec_by_idx.get(geom_section_idx)
        if geom_sec is None:
            continue
        lod = lod0_section_index - geom_section_idx
        try:
            candidate = _parse_pac_geometry_section(data, filename, descriptors, geom_sec, lod)
        except Exception as exc:
            logger.debug(
                "PAC %s: section %d (lod %d) recovery failed: %s",
                filename,
                geom_section_idx,
                lod,
                exc,
            )
            continue
        if not candidate.submeshes or candidate.total_faces <= 0:
            continue
        candidates.append(
            (
                candidate.total_faces,
                candidate.total_vertices,
                len(candidate.submeshes),
                geom_section_idx,
                candidate,
            )
        )

    if not candidates:
        return _pac_fallback_pam(data, filename)

    # The declared LOD0 is the model whenever it holds faces, also when a lower LOD
    # holds more: an edit can delete most of LOD0, and two shipped files (owlent,
    # gimmickchain_05_10m) store a denser LOD below it. The counts only choose
    # between lower LODs when LOD0 has nothing to read.
    candidates.sort(key=lambda item: (item[3] == lod0_section_index, *item[:4]), reverse=True)
    result = candidates[0][4]
    logger.info(
        "Parsed PAC %s: %d submeshes, %d verts, %d faces",
        filename,
        len(result.submeshes),
        result.total_vertices,
        result.total_faces,
    )
    return result


def _parse_pac_geometry_section(
    data: bytes,
    filename: str,
    descriptors: list[PacDescriptor],
    geom_sec: dict,
    lod: int,
) -> ParsedMesh:
    result = ParsedMesh(path=filename, format="pac")
    if lod < 0:
        raise ValueError("PAC LOD index is invalid.")

    total_indices = sum(d.index_counts[lod] for d in descriptors if lod < len(d.index_counts))
    vert_base, idx_byte_offset = _find_pac_section_layout(data, geom_sec, descriptors, lod, total_indices)
    index_region_start = idx_byte_offset

    desc_vert_offsets = []
    vert_cursor = vert_base
    for desc in descriptors:
        vertex_count = desc.vertex_counts[lod] if lod < len(desc.vertex_counts) else 0
        desc_vert_offsets.append(vert_cursor)
        vert_cursor += vertex_count * 40

    for di, desc in enumerate(descriptors):
        vc = desc.vertex_counts[lod] if lod < len(desc.vertex_counts) else 0
        ic = desc.index_counts[lod] if lod < len(desc.index_counts) else 0
        if vc == 0 and ic == 0:
            continue

        indices = _read_pac_indices(data, geom_sec["offset"], geom_sec["size"], idx_byte_offset, ic)

        vertex_owner_idx = di
        owner_vc = vc
        max_idx = max(indices) if indices else -1
        if max_idx >= vc:
            partner_idx = next(
                (
                    pj
                    for pj, partner in enumerate(descriptors)
                    if pj != di and lod < len(partner.vertex_counts) and partner.vertex_counts[lod] > max_idx
                ),
                None,
            )
            if partner_idx is not None:
                vertex_owner_idx = partner_idx
                owner_vc = descriptors[partner_idx].vertex_counts[lod]
            else:
                available_vc = max(0, (index_region_start - desc_vert_offsets[di]) // 40)
                if max_idx < available_vc:
                    owner_vc = max_idx + 1

        vertex_start = desc_vert_offsets[vertex_owner_idx]
        bulk = _decode_pac_vertex_records_bulk(
            data,
            geom_sec["offset"] + vertex_start,
            owner_vc,
            desc,
        )
        if bulk is not None:
            verts, uvs, normals, source_offsets, bone_indices, bone_weights = bulk
        else:
            verts = []
            uvs = []
            normals = []
            source_offsets = []
            bone_indices = []
            bone_weights = []

            for vi in range(owner_vc):
                rec_off = geom_sec["offset"] + vertex_start + vi * 40
                if rec_off + 40 > len(data):
                    break
                pos, uv, normal, bones, weights = _decode_pac_vertex_record(data, rec_off, desc)
                verts.append(pos)
                uvs.append(uv)
                normals.append(normal)
                source_offsets.append(rec_off)
                bone_indices.append(bones)
                bone_weights.append(weights)

        face_slots: list[int] = []
        faces = _pac_faces_from_indices(indices, len(verts), require_distinct=True, slots=face_slots)
        if faces is None:
            faces = []
            face_slots = []
            for i in range(0, len(indices) - 2, 3):
                a, b, c = indices[i], indices[i + 1], indices[i + 2]
                if a < len(verts) and b < len(verts) and c < len(verts) and len({a, b, c}) == 3:
                    faces.append((a, b, c))
                    face_slots.append(i // 3)

        bbox_max = tuple(desc.bbox_min[i] + desc.bbox_extent[i] for i in range(3))
        sm = SubMesh(
            name=desc.name,
            material=desc.material,
            texture=desc.name or desc.material,
            vertices=verts,
            uvs=uvs if len(uvs) == len(verts) else [],
            normals=normals if len(normals) == len(verts) else _compute_smooth_normals(verts, faces),
            faces=faces,
            bone_indices=bone_indices,
            bone_weights=bone_weights,
            source_vertex_map=list(range(len(verts))),
            source_vertex_map_authority="target_donor_record",
            source_bone_palette=tuple(desc.palette),
            source_skin_weight_layout=PAC_SKIN_WEIGHT_LAYOUT,
            vertex_count=len(verts),
            face_count=len(faces),
            source_vertex_offsets=source_offsets,
            source_index_offset=geom_sec["offset"] + idx_byte_offset,
            source_index_count=len(indices),
            source_face_slots=face_slots,
            source_vertex_stride=40,
            shader_masks=[(data[offset + 36] / 255., data[offset + 37] / 255., 1.)
                          for offset in source_offsets],
            source_descriptor_offset=desc.descriptor_offset,
            source_bbox_min=desc.bbox_min,
            source_bbox_extent=desc.bbox_extent,
            source_lod_count=desc.stored_lod_count,
        )
        if sm.vertices and sm.faces:
            result.submeshes.append(sm)
            result.has_bones = result.has_bones or any(bone_indices)

            if len(result.submeshes) == 1:
                result.bbox_min = desc.bbox_min
                result.bbox_max = bbox_max
            else:
                result.bbox_min = tuple(min(result.bbox_min[i], desc.bbox_min[i]) for i in range(3))
                result.bbox_max = tuple(max(result.bbox_max[i], bbox_max[i]) for i in range(3))

        idx_byte_offset += ic * 2

    result.total_vertices = sum(len(sm.vertices) for sm in result.submeshes)
    result.total_faces = sum(len(sm.faces) for sm in result.submeshes)
    result.has_uvs = any(sm.uvs for sm in result.submeshes)
    return result


def _pac_fallback_pam(data: bytes, filename: str) -> ParsedMesh:
    """Fallback: try parsing PAC as PAM (works for some small PAC files)."""
    try:
        result = parse_pam(data, filename)
        if result.total_vertices > 0:
            return result
    except Exception:
        pass
    logger.debug("PAC %s: unsupported format variant, skipping", filename)
    return ParsedMesh(path=filename, format="pac")


def _flatten_parsed_mesh_for_preview(mesh: ParsedMesh) -> PreviewMesh:
    """Flatten ParsedMesh submeshes into a single preview buffer."""
    preview = PreviewMesh(
        format=mesh.format,
        submesh_count=len(mesh.submeshes),
    )

    vert_offset = 0
    for sm in mesh.submeshes:
        preview.vertices.extend(sm.vertices)
        if sm.normals and len(sm.normals) == len(sm.vertices):
            preview.normals.extend(sm.normals)
        else:
            preview.normals.extend([(0.0, 1.0, 0.0)] * len(sm.vertices))
        preview.faces.extend((a + vert_offset, b + vert_offset, c + vert_offset) for a, b, c in sm.faces)
        vert_offset += len(sm.vertices)

    preview.total_vertices = len(preview.vertices)
    preview.total_faces = len(preview.faces)
    return preview


def _preview_mesh_has_valid_indices(preview: PreviewMesh) -> bool:
    """Check whether a flattened preview buffer is self-consistent."""
    if not preview.vertices or not preview.faces:
        return False
    max_idx = max(max(face) for face in preview.faces)
    return max_idx < len(preview.vertices)


def _emit_pac_preview_vertices(
    preview: PreviewMesh,
    data: bytes,
    base_off: int,
    count: int,
    desc: PacDescriptor,
) -> int:
    """Append positions and normals for contiguous records; returns how many."""

    bulk = _decode_pac_vertex_records_bulk(
        data,
        base_off,
        count,
        desc,
        include_uv=False,
        include_skin=False,
    )
    if bulk is not None:
        verts, _uvs, normals, _offsets, _bones, _weights = bulk
        preview.vertices.extend(verts)
        preview.normals.extend(normals)
        return len(verts)
    emitted = 0
    for vi in range(count):
        rec_off = base_off + vi * 40
        if rec_off + 40 > len(data):
            break
        pos, _, normal, _, _ = _decode_pac_vertex_record(data, rec_off, desc)
        preview.vertices.append(pos)
        preview.normals.append(normal)
        emitted += 1
    return emitted


def _emit_pac_preview_faces(
    preview: PreviewMesh,
    indices: list[int],
    emitted: int,
    vert_offset: int,
) -> None:
    """Append bounded, offset face triples exactly as the scalar loop did."""

    faces = _pac_faces_from_indices(
        indices,
        emitted,
        require_distinct=False,
        base_offset=vert_offset,
    )
    if faces is not None:
        preview.faces.extend(faces)
        return
    for i in range(0, len(indices) - 2, 3):
        a, b, c = indices[i], indices[i + 1], indices[i + 2]
        if a < emitted and b < emitted and c < emitted:
            preview.faces.append((a + vert_offset, b + vert_offset, c + vert_offset))


def _build_pac_preview_mesh(data: bytes, filename: str = "") -> PreviewMesh:
    """Build PAC preview buffers using the same flattening strategy as CDMB."""
    sections = _parse_par_sections(data)
    if not sections:
        return _flatten_parsed_mesh_for_preview(parse_pac(data, filename))

    sec_by_idx = {section["index"]: section for section in sections}
    sec0 = sec_by_idx.get(0)
    if sec0 is None:
        return _flatten_parsed_mesh_for_preview(parse_pac(data, filename))

    n_lods = data[sec0["offset"] + 4] if sec0["size"] >= 5 else 0
    if not 1 <= n_lods <= 4:
        return _flatten_parsed_mesh_for_preview(parse_pac(data, filename))
    lod0_section_index = _pac_lod0_section_index(sections, n_lods)
    geom_section_idx = next((idx for idx in range(lod0_section_index, lod0_section_index - n_lods, -1)
                            if idx in sec_by_idx), None)
    if geom_section_idx is None:
        return _flatten_parsed_mesh_for_preview(parse_pac(data, filename))

    geom_sec = sec_by_idx[geom_section_idx]
    lod = lod0_section_index - geom_section_idx
    descriptors = _validated_pac_descriptor_prefix(
        _find_pac_descriptors(data, sec0["offset"], sec0["size"], n_lods),
        sections,
        filename=filename,
        lod_count=n_lods,
    )
    if not descriptors:
        return _flatten_parsed_mesh_for_preview(parse_pac(data, filename))

    total_indices = sum(desc.index_counts[lod] for desc in descriptors)
    vert_base, idx_byte_offset = _find_pac_section_layout(data, geom_sec, descriptors, lod, total_indices)

    desc_vert_offsets = []
    cursor = vert_base
    for desc in descriptors:
        desc_vert_offsets.append(cursor)
        cursor += desc.vertex_counts[lod] * 40

    preview = PreviewMesh(format="pac")
    desc_output_offset: dict[int, int] = {}
    vert_offset = 0

    for di, desc in enumerate(descriptors):
        vc = desc.vertex_counts[lod]
        ic = desc.index_counts[lod]
        if vc == 0:
            idx_byte_offset += ic * 2
            continue

        vert_byte_offset = desc_vert_offsets[di]
        indices = _read_pac_indices(data, geom_sec["offset"], geom_sec["size"], idx_byte_offset, ic)
        max_idx = max(indices) if indices else 0

        if max_idx >= vc:
            partner_idx = next(
                (pj for pj, partner in enumerate(descriptors) if pj != di and partner.vertex_counts[lod] > max_idx),
                None,
            )

            if partner_idx is not None and partner_idx in desc_output_offset:
                base_offset = desc_output_offset[partner_idx]
                for i in range(0, len(indices) - 2, 3):
                    preview.faces.append((
                        indices[i] + base_offset,
                        indices[i + 1] + base_offset,
                        indices[i + 2] + base_offset,
                    ))
            else:
                source_offset = desc_vert_offsets[partner_idx] if partner_idx is not None else vert_byte_offset
                source_vc = descriptors[partner_idx].vertex_counts[lod] if partner_idx is not None else vc
                desc_output_offset[di] = vert_offset
                emitted = _emit_pac_preview_vertices(preview, data, geom_sec["offset"] + source_offset, source_vc, desc)
                _emit_pac_preview_faces(preview, indices, emitted, vert_offset)
                vert_offset += emitted
        else:
            desc_output_offset[di] = vert_offset
            emitted = _emit_pac_preview_vertices(preview, data, geom_sec["offset"] + vert_byte_offset, vc, desc)
            _emit_pac_preview_faces(preview, indices, emitted, vert_offset)
            vert_offset += emitted

        idx_byte_offset += ic * 2

    preview.submesh_count = len([desc for desc in descriptors if desc.vertex_counts[lod] > 0])
    preview.total_vertices = len(preview.vertices)
    preview.total_faces = len(preview.faces)
    expected_faces = total_indices // 3
    if not _preview_mesh_has_valid_indices(preview) or preview.total_faces < expected_faces:
        return _flatten_parsed_mesh_for_preview(parse_pac(data, filename))
    return preview


def build_preview_mesh(data: bytes, filename: str = "") -> PreviewMesh:
    """Build flattened preview buffers for Explorer rendering."""
    ext = os.path.splitext(filename.lower())[1]
    if ext == ".pac":
        return _build_pac_preview_mesh(data, filename)
    return _flatten_parsed_mesh_for_preview(parse_mesh(data, filename))


# ── Auto-detect and parse ────────────────────────────────────────────

def inspect_mesh_binary_layout(data: bytes, filename: str = "") -> MeshBinaryLayout:
    """Return best-effort layout metadata for mesh rebuild/replacement tools."""
    ext = os.path.splitext(filename.lower())[1]
    fmt = "pamlod" if ext == ".pamlod" else "pac" if ext == ".pac" else "pam"
    layout = MeshBinaryLayout(format=fmt)
    if not data or len(data) < 4 or data[:4] != PAR_MAGIC:
        layout.layout_confidence = "fallback_scan"
        layout.warnings.append("Input is missing the PAR mesh header.")
        return layout

    if fmt == "pac":
        return _inspect_pac_binary_layout(data, filename)
    if fmt == "pamlod":
        return _inspect_pamlod_binary_layout(data, filename)
    return _inspect_pam_binary_layout(data, filename)


def _compute_submesh_bbox(
    vertices: list[tuple[float, float, float]],
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    if not vertices:
        return (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
    xs, ys, zs = zip(*vertices)
    return (min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs))


def _submesh_descriptor_from_parsed(index: int, submesh: SubMesh) -> SubmeshDescriptor:
    bbox_min, bbox_max = _compute_submesh_bbox(submesh.vertices)
    vertex_start = submesh.source_vertex_offsets[0] if submesh.source_vertex_offsets else -1
    return SubmeshDescriptor(
        index=index,
        name=submesh.name,
        material=submesh.material,
        descriptor_offset=submesh.source_descriptor_offset,
        vertex_count=len(submesh.vertices),
        index_count=len(submesh.faces) * 3,
        face_count=len(submesh.faces),
        vertex_start_offset=vertex_start,
        index_start_offset=submesh.source_index_offset,
        vertex_stride=submesh.source_vertex_stride,
        bbox_min=bbox_min,
        bbox_max=bbox_max,
        lod_count=submesh.source_lod_count,
    )


def _inspect_pam_binary_layout(data: bytes, filename: str) -> MeshBinaryLayout:
    layout = MeshBinaryLayout(format="pam", index_size=2)
    try:
        parsed = parse_pam(data, filename)
    except Exception as exc:
        layout.layout_confidence = "fallback_scan"
        layout.warnings.append(f"PAM parse failed while inspecting layout: {exc}")
        return layout

    if len(data) >= HDR_GEOM_OFF + 4:
        layout.geometry_offset = struct.unpack_from("<I", data, HDR_GEOM_OFF)[0]
        layout.geometry_size = max(0, len(data) - layout.geometry_offset)
    layout.submesh_descriptors = [
        _submesh_descriptor_from_parsed(index, submesh)
        for index, submesh in enumerate(parsed.submeshes)
    ]
    layout.material_slots = [
        MaterialSlot(index=index, name=submesh.material, texture=submesh.texture)
        for index, submesh in enumerate(parsed.submeshes)
    ]
    layout.vertex_buffer_offset = min(
        (desc.vertex_start_offset for desc in layout.submesh_descriptors if desc.vertex_start_offset >= 0),
        default=-1,
    )
    layout.index_buffer_offset = min(
        (desc.index_start_offset for desc in layout.submesh_descriptors if desc.index_start_offset >= 0),
        default=-1,
    )
    strides = [desc.vertex_stride for desc in layout.submesh_descriptors if desc.vertex_stride > 0]
    layout.vertex_stride = max(set(strides), key=strides.count) if strides else 0
    if layout.geometry_offset >= 0:
        layout.section_ranges.append(BinarySectionRange("geometry", layout.geometry_offset, layout.geometry_size))
    return layout


def _inspect_pamlod_binary_layout(data: bytes, filename: str) -> MeshBinaryLayout:
    layout = MeshBinaryLayout(format="pamlod", index_size=2)
    try:
        parsed = parse_pamlod(data, filename)
    except Exception as exc:
        layout.layout_confidence = "fallback_scan"
        layout.warnings.append(f"PAMLOD parse failed while inspecting layout: {exc}")
        return layout
    if len(data) >= PAMLOD_GEOM_OFF + 4:
        layout.geometry_offset = struct.unpack_from("<I", data, PAMLOD_GEOM_OFF)[0]
        layout.geometry_size = max(0, len(data) - layout.geometry_offset)
    source_level = parsed.submeshes or next((lod for lod in parsed.lod_levels if lod), [])
    layout.submesh_descriptors = [
        _submesh_descriptor_from_parsed(index, submesh)
        for index, submesh in enumerate(source_level)
    ]
    layout.material_slots = [
        MaterialSlot(index=index, name=submesh.material, texture=submesh.texture)
        for index, submesh in enumerate(source_level)
    ]
    layout.lod_count = len(parsed.lod_levels)
    if layout.geometry_offset >= 0:
        layout.section_ranges.append(BinarySectionRange("geometry", layout.geometry_offset, layout.geometry_size))
    return layout


def _inspect_pac_binary_layout(data: bytes, filename: str) -> MeshBinaryLayout:
    layout = MeshBinaryLayout(format="pac", index_size=2)
    sections = _parse_par_sections(data)
    layout.section_ranges = [
        BinarySectionRange(f"section_{section['index']}", section["offset"], section["size"], section["index"])
        for section in sections
    ]
    sec_by_idx = {section["index"]: section for section in sections}
    sec0 = sec_by_idx.get(0)
    if sec0 is not None and sec0["size"] >= 5:
        layout.geometry_offset = sec0["offset"]
        layout.geometry_size = sec0["size"]
        layout.flags = struct.unpack_from("<I", data, sec0["offset"])[0]
        layout.lod_count = data[sec0["offset"] + 4]

    try:
        parsed = parse_pac(data, filename)
    except Exception as exc:
        layout.layout_confidence = "fallback_scan"
        layout.warnings.append(f"PAC parse failed while inspecting layout: {exc}")
        return layout

    layout.submesh_descriptors = [
        _submesh_descriptor_from_parsed(index, submesh)
        for index, submesh in enumerate(parsed.submeshes)
    ]
    if layout.submesh_descriptors and all(
        desc.vertex_start_offset >= 0 and desc.index_start_offset >= 0 and desc.vertex_stride > 0
        for desc in layout.submesh_descriptors
    ):
        layout.layout_confidence = "exact"
    layout.material_slots = [
        MaterialSlot(index=index, name=submesh.material or submesh.name, texture=submesh.texture)
        for index, submesh in enumerate(parsed.submeshes)
    ]
    layout.vertex_buffer_offset = min(
        (desc.vertex_start_offset for desc in layout.submesh_descriptors if desc.vertex_start_offset >= 0),
        default=-1,
    )
    layout.index_buffer_offset = min(
        (desc.index_start_offset for desc in layout.submesh_descriptors if desc.index_start_offset >= 0),
        default=-1,
    )
    strides = [desc.vertex_stride for desc in layout.submesh_descriptors if desc.vertex_stride > 0]
    layout.vertex_stride = max(set(strides), key=strides.count) if strides else 40
    return layout


def pac_bone_palette_candidates(
    data: bytes,
    *,
    search_limit: int | None = None,
    minimum_entries: int = 8,
    maximum_entries: int = 512,
) -> tuple[tuple[int, ...], ...]:
    """Bone-hash palette tables in PAC metadata, longest first.

    A skinned PAC carries its own bone palette: a u16 count followed by that
    many u32 ``.pab`` bone-name hashes. Every one of a vertex's six influence
    slots (``PAC_SKIN_SLOT_GROUPS``) indexes this table, which is what turns an
    opaque slot into a named skeleton bone.

    A rigidly bound mesh carries no palette and needs none, so returning nothing
    here is an answer and not a failure — see the layout notes above.

    Where the metadata decodes sequentially the palette is read in place and is
    the only candidate, whatever its length: a helmet's is one entry, the head
    bone. An empty result then means the PAC has no palette.

    Otherwise several byte runs can satisfy the shape, so every plausible table
    is returned and the caller picks the one that actually resolves against a
    skeleton — see :func:`resolve_pac_bone_palette`. Guessing here instead
    would silently mis-name bones.
    """

    if search_limit is None and minimum_entries == 8 and maximum_entries == 512:
        decoded = decoded_pac_bone_palette(data)
        if decoded is not None:
            return (decoded,) if decoded else ()
    return _pac_bone_palette_candidates(data, search_limit=search_limit,
        minimum_entries=minimum_entries, maximum_entries=maximum_entries)


def decoded_pac_bone_palette(data: bytes) -> tuple[int, ...] | None:
    """The PAC's own bone-hash palette read by sequential decoding, or None.

    None means this metadata layout is not decoded, never that the palette is
    empty. The scan in :func:`pac_bone_palette_candidates` cannot stand in for
    this read on a short palette: it needs eight entries to tell a table from
    chance, and embedded collision data alone yields dozens of longer runs that
    are not palettes.

    A PAC that embeds bones of its own is left undecoded here. A weapon's
    palette is its embedded ``B_Weapon_0001`` root, and the one creature rig
    that has a bone of that name is not the weapon's skeleton.
    """

    from .pabv_parser import decode_pac_embedded_volumes

    try:
        volumes = decode_pac_embedded_volumes(data)
    except (ValueError, struct.error, IndexError):
        return None
    palette = volumes.bone_palette
    if volumes.model_bones or len(set(palette)) != len(palette):
        return None
    return palette


def _pac_bone_palette_candidates(data, *, search_limit=None, minimum_entries=8,
                                 maximum_entries=512, matching_hashes=None):
    search_start = 16
    if search_limit is None:
        # Current garments can carry more than 60 KB of metadata before their
        # palette. Use the declared metadata boundary, never a geometry scan.
        sections = _parse_par_sections(data) if len(data) >= 80 and data[:4] == PAR_MAGIC else ()
        metadata = next((section for section in sections if section["index"] == 0), None)
        search_limit = metadata["offset"] + metadata["size"] if metadata else 4096
        if metadata:
            search_start = metadata["offset"]
            search_limit = min(search_limit, *(section["offset"] for section in sections if section["index"] != 0), len(data))
    found: list[tuple[int, tuple[int, ...]]] = []
    limit = min(int(search_limit), max(0, len(data) - 6))
    offsets = range(search_start, limit)
    np = _np_module()
    if np is not None and limit > search_start:
        # Metadata counts can begin at either byte alignment. Reject impossible
        # counts in one bounded view before unpacking candidate hash tables.
        counts = np.ndarray((limit - search_start,), dtype="<u2", buffer=data,
                            offset=search_start, strides=(1,))
        offsets = (np.flatnonzero((counts >= minimum_entries) & (counts <= maximum_entries)) + search_start).tolist()
    for offset in offsets:
        count = struct.unpack_from("<H", data, offset)[0]
        if not minimum_entries <= count <= maximum_entries:
            continue
        if offset + 2 + count * 4 > min(int(search_limit), len(data)):
            continue
        if matching_hashes is not None and struct.unpack_from("<I", data, offset + 2)[0] not in matching_hashes:
            continue
        values = struct.unpack_from(f"<{count}I", data, offset + 2)
        # Real hashes are large and unique; counts and offsets are neither.
        if (values and min(values) < 0x10000) or len(set(values)) != count:
            continue
        found.append((count, values))
    found.sort(key=lambda item: -item[0])
    return tuple(values for _count, values in found)


def _pac_embeds_bones(data: bytes) -> bool:
    """Whether the PAC decodes and carries bone records of its own."""

    from .pabv_parser import decode_pac_embedded_volumes

    try:
        return bool(decode_pac_embedded_volumes(data).model_bones)
    except (ValueError, struct.error, IndexError):
        return False


def resolve_pac_bone_palette(data: bytes, skeleton: object) -> tuple[int, ...]:
    """Map PAC influence slots to skeleton bone indices, or () if unresolved.

    Uses the palette read in place where the metadata decodes, and otherwise
    picks the candidate table whose hashes all resolve against ``skeleton``, so
    a mismatched or missing skeleton yields nothing rather than a wrong
    palette. A mesh bound to a bone the skeleton lacks has no palette to find
    here, so callers must treat an empty result as "nothing to name here"
    rather than as an error.
    """

    bones = tuple(getattr(skeleton, "bones", ()) or ())
    if not bones:
        return ()
    by_hash: dict[int, int] = {}
    for position, bone in enumerate(bones):
        try:
            name_hash = int(getattr(bone, "name_hash", 0))
        except (TypeError, ValueError):
            continue
        by_hash.setdefault(name_hash, position)
    decoded = decoded_pac_bone_palette(data)
    if decoded is not None:
        if not decoded or any(value not in by_hash for value in decoded):
            return ()
        return tuple(by_hash[value] for value in decoded)
    best: tuple[int, ...] = ()
    ambiguous = False
    # Eyes can carry a single explicit bone. Accept short tables only here,
    # where every hash must resolve against the selected skeleton, and only
    # for a PAC with no bones of its own: a weapon's one-entry palette names
    # its embedded root, which says nothing about a character rig.
    minimum_entries = 8 if _pac_embeds_bones(data) else 1
    for candidate in _pac_bone_palette_candidates(data, minimum_entries=minimum_entries, matching_hashes=by_hash):
        if len(candidate) < len(best) or any(value not in by_hash for value in candidate):
            continue
        resolved = tuple(by_hash[value] for value in candidate)
        if len(resolved) == len(best):
            ambiguous |= resolved != best
        else:
            best, ambiguous = resolved, False
    return () if ambiguous else best


def parse_mesh(data: bytes, filename: str = "") -> ParsedMesh:
    """Auto-detect file type and parse accordingly."""
    _reject_path_argument(data, "parse_mesh")
    ext = os.path.splitext(filename.lower())[1]
    if ext == ".pamlod":
        return parse_pamlod(data, filename)
    elif ext == ".pac":
        return parse_pac(data, filename)
    else:
        return parse_pam(data, filename)


def is_mesh_file(path: str) -> bool:
    """Check if a file path is a supported mesh format."""
    ext = os.path.splitext(path.lower())[1]
    return ext in (".pam", ".pamlod", ".pac")
