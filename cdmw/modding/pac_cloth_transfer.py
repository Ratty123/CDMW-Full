"""Reproject existing PAC render bindings without changing the simulation mesh."""

from __future__ import annotations

import math
import struct
from collections.abc import Mapping, Sequence

from cdmw.domain.mesh.weight_transfer import nearest_surface_samples, spatial_transfer_distance_limit
from .mesh_parser import PAC_SKIN_EXTRA_INDEX_SENTINEL, _decode_pac_skin_influences
from .pac_cloth import pac_cloth_binding, pac_cloth_lods
from .pac_cloth_guides import decode_pac_cloth_guides


class _TooFarFromSurface(ValueError):
    """A vertex has no surface close enough to take a cloth binding from."""


def _interpolate(bindings, corners, factors):
    """Interpolate guide influence separately from the normalized guide mix."""
    if max(factors) >= 1.0 - 1e-8:
        # Preserve the source slots and raw byte weights even if their total
        # differs slightly from 255. Rigid corners also stay rigid.
        return bindings[corners[factors.index(max(factors))]]
    guide_mix = {}
    influence = 0.0
    for index, factor in zip(corners, factors, strict=True):
        binding = bindings[index]
        if binding is None:
            continue
        blend, guides, weights = binding
        contribution = factor * (63 - blend)
        influence += contribution
        total = sum(weights)
        for guide, weight in zip(guides, weights, strict=True):
            if weight:
                guide_mix[guide] = guide_mix.get(guide, 0.0) + contribution * weight / total
    # Quantize the skeletal blend itself, as PacClothRule.blend does. Rounding
    # guide influence first would choose the opposite byte at half steps.
    blend = round(63 - influence)
    if blend == 63:
        return None
    # PAC render vertices have four slots. Use deterministic largest-remainder
    # rounding so the packed weights sum to 255 even at shared edges.
    guides = sorted(guide_mix, key=lambda g: (-guide_mix[g], g))[:4]
    weights = _bytes_to_255([guide_mix[g] for g in guides])
    padding = [0] * (4 - len(guides))
    return blend, tuple(guides + padding), tuple(weights + padding)


def _bytes_to_255(shares):
    total = sum(shares)
    scaled = [255.0 * share / total for share in shares]
    weights = [math.floor(value) for value in scaled]
    order = sorted(range(len(shares)), key=lambda i: weights[i] - scaled[i])
    for i in order[:255 - sum(weights)]:
        weights[i] += 1
    return weights


def _single_precision(positions):
    """Positions as a GLB or Blender file holds them, so an unmoved vertex still equals its original."""
    import numpy as np

    return map(tuple, np.asarray(positions, dtype=np.float32).reshape(-1, 3).tolist())


def _project(part, bindings, targets, label, only=None):
    """Sample only this part's own LOD. Unmoved vertices keep their own binding, without a surface search.

    With ``only``, just those targets are looked at; the others come back rigid.
    """
    known = {}
    for row, position in enumerate(_single_precision(part.vertices)):
        known.setdefault(position, []).append(row)
    projected = []
    missing = []
    for index, position in enumerate(_single_precision(targets)):
        if only is not None and index not in only:
            projected.append(None)
            continue
        rows = known.get(position)
        if rows is None:
            missing.append(index)
            projected.append(None)
        elif index in rows:
            projected.append(bindings[index])
        else:
            # Layers that touch here can follow different guides: use the mix of them.
            choices = [row for n, row in enumerate(rows) if bindings[row] not in [bindings[r] for r in rows[:n]]]
            projected.append(_interpolate(bindings, choices, [1.0 / len(choices)] * len(choices)))
    if not missing:
        return projected
    faces = [face for face in part.faces if len({tuple(part.vertices[i]) for i in face}) == 3]
    if not faces:
        raise ValueError(f"{label} has no surface for cloth transfer.")
    # Giving each vertex its own unit weight makes the closest-surface sampler
    # return the actual corner IDs and barycentric coefficients of that face.
    count = len(part.vertices)
    samples = nearest_surface_samples(
        [targets[index] for index in missing], part.vertices, faces,
        [(index,) for index in range(count)], [(1.0,)] * count,
    )
    reach = spatial_transfer_distance_limit(part.vertices)
    for index, sample in zip(missing, samples, strict=True):
        if sample.source_face is None or sample.distance > reach:
            raise _TooFarFromSurface(f"{label} vertex {index} is too far from the original surface to transfer cloth "
                                     f"({sample.distance:.5g}, limit {reach:.5g}). Align the mesh or create new guides.")
        projected[index] = _interpolate(bindings, sample.bone_indices, sample.bone_weights)
    return projected


def cloth_bound_vertices(original: bytes, index: int, positions: Sequence, candidates, *, appearance=None) -> set[int]:
    """The ``candidates`` among a replacement's vertices that a transfer binds to cloth at any stored LOD."""
    bound = set()
    for source in pac_cloth_lods(original):
        donor = (appearance.to_neutral(source) if appearance is not None else source).submeshes[index]
        bindings = [pac_cloth_binding(original, offset) for offset in source.submeshes[index].source_vertex_offsets]
        if not any(bindings):
            continue
        try:
            projected = _project(donor, bindings, positions, donor.name, candidates)
        except _TooFarFromSurface:
            continue  # the transfer repeats LOD0's bindings there, or refuses LOD0 itself
        bound.update(vertex for vertex, binding in enumerate(projected) if binding is not None)
    return bound


def _keep_four_strongest_bones(result, offset):
    """An edit's new vertex mixes the bones of those it was made of, up to six. A cloth
    vertex has room for four: the cloth guides' indices take the other slots."""
    first, second = struct.unpack_from("<2I", result, offset + 20)
    slots = [word >> shift & 1023 for word in (first, second) for shift in (0, 10, 20)]
    weights = result[offset + 28:offset + 34]
    kept = sorted(sorted(range(6), key=lambda i: -weights[i])[:4])
    struct.pack_into("<2I", result, offset + 20,
                     first & 0xC0000000 | sum(slots[i] << 10 * n for n, i in enumerate(kept[:3])),
                     second & 0xC0000000 | slots[kept[3]])
    result[offset + 28:offset + 34] = bytes([*_bytes_to_255([weights[i] for i in kept]), 0, 0])


def _write_binding(result, offset, binding, label, mixed=False):
    rigid = result[offset + 39] & 63 == 63
    if binding is None and rigid:
        return  # the fifth and sixth skeletal slots belong to ordinary skinning
    if mixed and binding is not None and rigid and any(result[offset + 32:offset + 34]):
        _keep_four_strongest_bones(result, offset)
    before = _decode_pac_skin_influences(result, offset)
    if binding is not None and (not before[0] or (rigid and any(result[offset + 32:offset + 34]))):
        raise ValueError(f"{label} needs one to four skeletal influences per cloth vertex. "
                         "Review and limit the weights before applying.")
    word = struct.unpack_from("<I", result, offset + 24)[0] & 0xC00003FF
    if binding is None:
        blend = 63
        result[offset + 12:offset + 16] = PAC_SKIN_EXTRA_INDEX_SENTINEL
        result[offset + 32:offset + 36] = bytes(4)
    else:
        blend, indices, weights = binding
        word |= (indices[0] << 10) | (indices[1] << 20)
        struct.pack_into("<2e", result, offset + 12, *indices[2:])
        result[offset + 32:offset + 36] = bytes(weights)
    struct.pack_into("<I", result, offset + 24, word)
    result[offset + 39] = (result[offset + 39] & 0xC0) | blend
    if _decode_pac_skin_influences(result, offset) != before or pac_cloth_binding(result, offset) != binding:
        raise ValueError(f"{label} could not retain the skeletal weights and cloth bindings together.")


def transfer_pac_cloth_bindings(
    original: bytes, rebuilt: bytes, frames: Mapping[int, tuple[Sequence, Sequence, int, Sequence]], *,
    appearance=None,
) -> bytes:
    """Transfer after geometry packing, before user-authored reductions and jiggle.

    Use the immutable import frame for projection. Sculpting or moving the mesh
    later must not cause vertices to slide between guides. The replacement writer
    packs the full LOD0 topology in every rebuilt level. Check that the packed
    vertex order agrees before using that frame. A simplified surface can be too far
    away from its own full model. Every level follows the same guides, so such a level
    takes the bindings found on LOD0.

    Each frame is ``(positions, faces, kept, sources)``. With ``kept``, that many leading
    vertices are the part's own: every rebuilt level holds the full LOD0 mesh, so they keep
    their LOD0 bindings there. Geometry joined behind them stays rigid. With ``sources``, an
    edit changed the vertices since: each row names the positions one vertex was made of.
    """
    if not frames:
        return rebuilt
    try:
        guides = decode_pac_cloth_guides(original)
    except ValueError as exc:
        raise ValueError(f"Cloth transfer requires a readable original guide mesh. {exc}") from exc
    if guides is None or not 1 <= len(guides.vertices) <= 1024:
        raise ValueError("Cloth transfer requires a readable original guide mesh with 1 to 1024 guides.")
    if decode_pac_cloth_guides(rebuilt) != guides:
        raise ValueError("The replacement changed the original cloth guide mesh.")
    sources, targets = pac_cloth_lods(original), pac_cloth_lods(rebuilt)
    if len(sources) != len(targets) or any(type(i) is not int or not 0 <= i < len(sources[0].submeshes)
                                          for i in frames):
        raise ValueError("Cloth transfer cannot match the original PAC part and LOD layout.")
    result = bytearray(rebuilt)
    transferred, full = set(), {}
    for lod, (source, target) in enumerate(zip(sources, targets, strict=True)):
        if len(source.submeshes) != len(target.submeshes):
            raise ValueError("Cloth transfer cannot match the replacement to its original parts.")
        displayed = appearance.to_neutral(source) if appearance is not None else source
        for index in sorted(frames):
            donor, imported = displayed.submeshes[index], target.submeshes[index]
            label = f"{donor.name} (part {index}, LOD {lod})"
            if donor.source_descriptor_offset != imported.source_descriptor_offset:
                raise ValueError(f"{label} lost its original draw descriptor.")
            bindings = [pac_cloth_binding(original, offset) for offset in source.submeshes[index].source_vertex_offsets]
            if any(row and max(row[1]) >= len(guides.vertices) for row in bindings):
                raise ValueError(f"{label} refers to a missing cloth guide.")
            if any(bindings):
                positions, faces, kept, vertex_sources = frames[index]
                if len(vertex_sources or positions) == len(imported.vertices) and list(faces) == imported.faces:
                    if kept and index in full:
                        projected = full[index]
                    else:
                        try:
                            # An edit may have removed the vertices that were too far away.
                            used = {vertex for row in vertex_sources for vertex, _weight in row} if vertex_sources else None
                            projected = _project(donor, bindings, positions[:kept or None], label, used)
                        except _TooFarFromSurface:
                            if index not in full:
                                raise
                            projected = full[index]
                        else:
                            projected += [None] * (len(positions) - len(projected))
                            if vertex_sources:
                                projected = [_interpolate(projected, *zip(*row)) for row in vertex_sources]
                    if kept or not lod:
                        full[index] = projected
                elif lod and imported.faces == donor.faces and imported.vertices == source.submeshes[index].vertices:
                    # The writer retained a distinct, unchanged lower LOD.
                    projected = bindings
                else:
                    raise ValueError(f"{label} lost the vertex order required for cloth transfer.")
                if not any(projected) and not vertex_sources:
                    raise ValueError(f"{label} has no matching cloth vertices on the replacement.")
                transferred.add(index)
            else:
                # The generic writer may inherit LOD0 rows on a rigid lower LOD.
                projected = [None] * len(imported.vertices)
            mixed = {vertex for vertex, row in enumerate(frames[index][3]) if len(row) > 1}
            first = full.get(index) if lod and len(full.get(index, ())) == len(projected) else None
            for vertex, (binding, offset) in enumerate(zip(projected, imported.source_vertex_offsets, strict=True)):
                if (first and first[vertex] is None and result[offset + 39] & 63 == 63
                        and any(result[offset + 32:offset + 34])):
                    # Rigid on LOD0 with five or six bones. A lower level repeats the vertex, and
                    # the original's coarser surface there may touch cloth, which holds only four.
                    binding = None
                _write_binding(result, offset, binding, label, vertex in mixed)
    if transferred != set(frames):
        raise ValueError("A part selected for cloth transfer has no original bindings.")
    return bytes(result)
