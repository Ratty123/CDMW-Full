"""An owned PAC whose lower LODs are thinned the way CDMW wrote them before 0.12.0-alpha.6."""

from __future__ import annotations

import struct

from cdmw.modding.mesh_pac_builder import _assemble_pac_sections
from cdmw.modding.pac_lod_repair import _layout
from tests.test_pac_cloth_guide_builder import guide_free_pac


def grid(size: int = 9):
    """A flat sheet of (size - 1) squared quads, split into triangles that share vertices."""
    points = [(x / (size - 1), y / (size - 1), 0.0) for y in range(size) for x in range(size)]
    faces = []
    for y in range(size - 1):
        for x in range(size - 1):
            a = y * size + x
            faces += [(a, a + 1, a + size), (a + 1, a + size + 1, a + size)]
    return points, faces


def old_thinned_lod(vertices: bytes, indices: bytes, target: int) -> tuple[bytes, bytes]:
    """The writer CDMW had until 0.12.0-alpha.5: every Nth triangle, vertices numbered as they appear."""
    flat = struct.unpack(f"<{len(indices) // 2}H", indices)
    faces = [flat[i:i + 3] for i in range(0, len(flat), 3)]
    step = -(-len(faces) // target)
    numbers: dict[int, int] = {}
    kept = [numbers.setdefault(index, len(numbers)) for face in faces[::step][:target] for index in face]
    return (b"".join(vertices[index * 40:index * 40 + 40] for index in numbers), struct.pack(f"<{len(kept)}H", *kept))


def write_lods(data: bytes, levels: dict[int, list[tuple[bytes, bytes]]]) -> bytes:
    """``data`` with these (vertex bytes, index bytes) per part and LOD."""
    layout = _layout(data)
    head = layout.sections[0]
    metadata = bytearray(data[head["offset"]:head["offset"] + head["size"]])
    records = {**layout.records, **levels}
    payloads, splits = {}, {}
    for part, descriptor in enumerate(layout.descriptors):
        start = descriptor.descriptor_offset - head["offset"] + 40
        for lod, (vertices, indices) in enumerate(records[part]):
            struct.pack_into("<H", metadata, start + 2 * lod, len(vertices) // 40)
            struct.pack_into("<I", metadata, start + 2 * layout.lod_count + 4 * lod, len(indices) // 2)
    for lod in range(layout.lod_count):
        section = layout.lod0_section - lod
        vertices = b"".join(records[part][lod][0] for part in range(len(records)))
        payloads[section] = vertices + b"".join(records[part][lod][1] for part in range(len(records)))
        splits[section] = len(vertices)
    return _assemble_pac_sections(data, metadata, payloads, splits, {}, layout.lod0_section, layout.lod_count)


def intact_pac(*, parts: int = 2) -> bytes:
    """Sheets that hold their full model at every LOD, each vertex with its own UV."""
    points, faces = grid()
    data = guide_free_pac(lods=4, parts=parts, shapes={part: (points, faces) for part in range(parts)})
    levels = {}
    for part, stored in _layout(data).records.items():
        vertices = bytearray(stored[0][0])
        for index in range(len(vertices) // 40):
            struct.pack_into("<2e", vertices, index * 40 + 8, points[index][0], points[index][1])
        levels[part] = [(bytes(vertices), stored[0][1])] * 4
    return write_lods(data, levels)


def broken_pac(*, parts: int = 2, broken=(0,), targets=(64, 32, 1)) -> bytes:
    data = intact_pac(parts=parts)
    levels = {}
    for part in broken:
        full = _layout(data).records[part][0]
        levels[part] = [full, *(old_thinned_lod(*full, target) for target in targets)]
    return write_lods(data, levels)
