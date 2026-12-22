"""Take triangles out of a PAC without changing a single count in the file."""

from __future__ import annotations

import math
import struct
from collections.abc import Mapping, Sequence

__all__ = ["collapse_faces"]


def _area(vertices, face) -> float:
    a, b, c = (vertices[corner] for corner in face)
    u, v = [q - p for p, q in zip(a, b)], [q - p for p, q in zip(a, c)]
    return math.hypot(u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])


def collapse_faces(data: bytes, mesh, kept: Mapping[int, Sequence[int]]) -> bytes:
    """`data` with every removed triangle folded onto its Part's smallest kept one.

    The way out when the close-up model would end up with fewer triangles than the next
    simpler one, which CDMW could not tell apart when it reads the file back. All counts stay
    the same; game meshes themselves hold triangles that repeat.
    """

    from .mesh_parser import parse_pac

    result = bytearray(data)
    expected = {}
    for index, stays in kept.items():
        part = mesh.submeshes[index]
        start, faces = int(part.source_index_offset), [tuple(int(v) for v in face[:3]) for face in part.faces]
        end = start + len(faces) * 6
        if start <= 0 or end > len(data) or list(struct.iter_unpack("<3H", data[start:end])) != faces:
            raise ValueError(f"Part '{part.name}' has no readable triangle list.")
        if not stays:
            raise ValueError(f"Part '{part.name}' has no triangle left.")
        keep = set(stays)
        smallest = faces[min(stays, key=lambda face: _area(part.vertices, faces[face]))]
        for face in range(len(faces)):
            if face not in keep:
                faces[face] = smallest
                struct.pack_into("<3H", result, start + face * 6, *faces[face])
        expected[index] = faces
    rebuilt = bytes(result)
    parsed = parse_pac(rebuilt, str(getattr(mesh, "path", "") or ""))
    for index, part in enumerate(mesh.submeshes):
        faces = expected.get(index, [tuple(int(v) for v in face[:3]) for face in part.faces])
        if [tuple(face) for face in parsed.submeshes[index].faces] != faces:
            raise ValueError(f"Part '{part.name}' did not read back after its triangles were removed.")
    return rebuilt
