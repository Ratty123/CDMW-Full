"""What the exact PAC skin writer can store in place, without Qt or a session.

The writer patches only the LOD 0 skin lanes of 40-byte ``pac_slot_u10x6``
records. A Part qualifies when each of its vertices is one original record (the
unchanged Part, or what Face Delete and Remove Doubles left of it), its palette
is that of the original parse, and every row uses
one to its record's capacity of unique in-palette slots with finite,
non-negative weights summing to one. A record holds six skeletal influences, or
four when its cloth gate marks it as simulated.
"""

from __future__ import annotations

import math

from cdmw.domain.mesh.topology import validate_topology_provenance
from cdmw.modding.mesh_parser import (
    PAC_SKIN_GATE_DISABLED,
    PAC_SKIN_GATE_MASK,
    PAC_SKIN_GATE_OFFSET,
    PAC_SKIN_PALETTE_SLOTS,
    PAC_SKIN_WEIGHT_LAYOUT,
)


def pac_skin_row_capacity(original_data: bytes, offset: int) -> int:
    """Skeletal influences the record at ``offset`` holds."""
    gate = original_data[offset + PAC_SKIN_GATE_OFFSET] & PAC_SKIN_GATE_MASK
    return PAC_SKIN_PALETTE_SLOTS if gate == PAC_SKIN_GATE_DISABLED else 4


def _record_rows(original: object, current: object) -> tuple[int, ...] | None:
    """The original vertex each current one still is, or None where that is not proven."""
    count = len(tuple(getattr(original, "vertices", ()) or ()))
    vertices = tuple(getattr(current, "vertices", ()) or ())
    faces = tuple(getattr(current, "faces", ()) or ())
    provenance = getattr(current, "topology_provenance", None)
    if provenance is None:
        unchanged = len(vertices) == count and faces == tuple(getattr(original, "faces", ()) or ())
        return tuple(range(count)) if unchanged else None
    if (
        validate_topology_provenance(provenance, output_vertex_count=len(vertices), output_face_count=len(faces))
        or provenance.original_vertex_count != count
        or provenance.original_face_count != len(tuple(getattr(original, "faces", ()) or ()))
        or provenance.derived_vertex_count
    ):
        return None
    rows = tuple(origin.direct_parent for origin in provenance.vertex_origins)
    return rows if len(set(rows)) == len(rows) else None


def pac_skin_part_layout_matches(original: object, current: object, original_data: bytes) -> bool:
    """``current`` holds only ``original``'s own 40-byte records, with its source map and palette."""
    rows = _record_rows(original, current)
    if not rows:
        return False
    original_count = len(tuple(getattr(original, "vertices", ()) or ()))
    if tuple(getattr(original, "source_vertex_map", ()) or ()) != tuple(range(original_count)):
        return False
    if tuple(getattr(current, "source_vertex_map", ()) or ()) != rows:
        return False
    if tuple(getattr(current, "source_bone_palette", ()) or ()) != tuple(
        getattr(original, "source_bone_palette", ()) or ()
    ):
        return False
    for part in (original, current):
        if str(getattr(part, "source_skin_weight_layout", "") or "") != PAC_SKIN_WEIGHT_LAYOUT:
            return False
        if int(getattr(part, "source_vertex_stride", 0) or 0) != 40:
            return False
    original_offsets = tuple(getattr(original, "source_vertex_offsets", ()) or ())
    if len(original_offsets) != original_count:
        return False
    if tuple(getattr(current, "source_vertex_offsets", ()) or ()) != tuple(original_offsets[row] for row in rows):
        return False
    try:
        return not any(int(offset) < 0 or int(offset) + 40 > len(original_data) for offset in original_offsets)
    except (TypeError, ValueError, OverflowError):
        return False


def pac_skin_rows_safe(submesh: object, vertex_count: int, palette_size: int, original_data: bytes) -> bool:
    """Every row of ``submesh`` fits its record and the palette."""
    index_rows = tuple(getattr(submesh, "bone_indices", ()) or ())
    weight_rows = tuple(getattr(submesh, "bone_weights", ()) or ())
    offsets = tuple(getattr(submesh, "source_vertex_offsets", ()) or ())
    if not len(index_rows) == len(weight_rows) == len(offsets) == vertex_count:
        return False
    for raw_indices, raw_weights, raw_offset in zip(index_rows, weight_rows, offsets):
        try:
            indices = tuple(int(value) for value in tuple(raw_indices or ()))
            weights = tuple(float(value) for value in tuple(raw_weights or ()))
            offset = int(raw_offset)
        except (TypeError, ValueError, OverflowError):
            return False
        if offset < 0 or offset + 40 > len(original_data):
            return False
        if not 1 <= len(indices) == len(weights) <= pac_skin_row_capacity(original_data, offset):
            return False
        if len(set(indices)) != len(indices):
            return False
        if any(index < 0 or index > 1023 or index >= palette_size for index in indices):
            return False
        if any(not math.isfinite(weight) or weight < 0.0 for weight in weights):
            return False
        if not math.isclose(sum(weights), 1.0, rel_tol=1.0e-6, abs_tol=1.0e-6):
            return False
    return True


def replacement_skin_part_safe(original: object, current: object, palette_size: int) -> bool:
    """An imported replacement part whose rows the replacement writer can encode.

    The writer builds new 40-byte records for an imported part on ``original``'s
    layout, so there are no original records to patch: every vertex needs one
    to six unique in-palette slots with finite, non-negative weights summing to
    one (within a byte step).
    """
    if str(getattr(original, "source_skin_weight_layout", "") or "") != PAC_SKIN_WEIGHT_LAYOUT:
        return False
    if int(getattr(original, "source_vertex_stride", 0) or 0) != 40:
        return False
    vertices = tuple(getattr(current, "vertices", ()) or ())
    index_rows = tuple(getattr(current, "bone_indices", ()) or ())
    weight_rows = tuple(getattr(current, "bone_weights", ()) or ())
    if not vertices or not len(index_rows) == len(weight_rows) == len(vertices):
        return False
    for raw_indices, raw_weights in zip(index_rows, weight_rows):
        try:
            indices = tuple(int(value) for value in tuple(raw_indices or ()))
            weights = tuple(float(value) for value in tuple(raw_weights or ()))
        except (TypeError, ValueError, OverflowError):
            return False
        if not 1 <= len(indices) == len(weights) <= PAC_SKIN_PALETTE_SLOTS or len(set(indices)) != len(indices):
            return False
        if any(index < 0 or index > 1023 or index >= palette_size for index in indices):
            return False
        if any(not math.isfinite(weight) or weight < 0.0 for weight in weights):
            return False
        if not math.isclose(sum(weights), 1.0, rel_tol=0.0, abs_tol=1.0 / 255.0):
            return False
    return True


__all__ = ["pac_skin_part_layout_matches", "pac_skin_row_capacity", "pac_skin_rows_safe", "replacement_skin_part_safe"]
