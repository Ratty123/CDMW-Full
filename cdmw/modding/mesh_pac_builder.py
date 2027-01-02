"""PAC rebuild helpers for mesh round-trip imports."""

from __future__ import annotations

import copy
import math
import struct
from typing import Mapping, Sequence

from cdmw.domain.mesh.operations import mesh_edit_operations_from_dicts
from cdmw.domain.mesh.weight_transfer import nearest_point_indices

from .logging import get_logger
from .mesh_builder_common import _align_submesh_order_like_original, _compute_bbox
from .mesh_parser import (
    PAC_SKIN_EXTRA_INDEX_OFFSET,
    PAC_SKIN_EXTRA_INDEX_SENTINEL,
    PAC_SKIN_GATE_DISABLED,
    PAC_SKIN_GATE_MASK,
    PAC_SKIN_GATE_OFFSET,
    PAC_SKIN_INFLUENCES,
    PAC_SKIN_PALETTE_SLOTS,
    PAC_SKIN_WEIGHT_OFFSET,
    ParsedMesh,
    SubMesh,
    _compute_smooth_normals,
    _find_pac_descriptors,
    _find_pac_section_layout,
    _np_module,
    _pac_descriptor_record_length as _parser_descriptor_record_length,
    _pac_lod0_section_index,
    _parse_pac_geometry_section,
    _parse_par_sections,
    _validated_pac_descriptor_prefix,
    parse_pac,
)
from .mesh_skinning import (
    PAC_SKIN_WEIGHT_LAYOUT,
    pac_skin_export_enabled,
    pac_skin_weights_changed,
    patch_pac_vertex_skin,
    source_vertex_map_is_target_donor_lineage,
)
from .pac_cloth import pac_cloth_binding

logger = get_logger("core.mesh_importer")

def _quantize_pac_u16(value: float, bbox_min: float, bbox_extent: float) -> int:
    """Float -> PAC uint16 quantized using bbox min/extent encoding."""
    if abs(bbox_extent) < 1e-10:
        return 0
    t = (value - bbox_min) / bbox_extent
    t = max(0.0, min(1.0, t))
    return min(32767, max(0, round(t * 32767.0)))


def _pack_pac_uv(uv, submesh_index: int, vertex_index: int) -> bytes:
    try:
        if len(uv) != 2 or not all(math.isfinite(value) for value in uv):
            raise ValueError("Non-finite or incomplete UV.")
        return struct.pack("<2e", *uv)
    except (TypeError, ValueError, OverflowError, struct.error) as exc:
        raise ValueError(
            f"PAC UV for submesh {submesh_index} vertex {vertex_index} must fit finite half-float coordinates."
        ) from exc


def _patch_pac_descriptor_bounds(
    data: bytearray,
    descriptor_offset: int,
    bbox_min: tuple[float, float, float],
    bbox_extent: tuple[float, float, float],
) -> None:
    """Update a PAC descriptor's bbox min/extent floats in section 0."""
    if descriptor_offset < 0 or descriptor_offset + 35 > len(data):
        return

    floats_off = descriptor_offset + 3
    struct.pack_into("<f", data, floats_off + 2 * 4, bbox_min[0])
    struct.pack_into("<f", data, floats_off + 3 * 4, bbox_min[1])
    struct.pack_into("<f", data, floats_off + 4 * 4, bbox_min[2])
    struct.pack_into("<f", data, floats_off + 5 * 4, bbox_extent[0])
    struct.pack_into("<f", data, floats_off + 6 * 4, bbox_extent[1])
    struct.pack_into("<f", data, floats_off + 7 * 4, bbox_extent[2])

def _pac_submesh_match_score(imported_sm: SubMesh, original_sm: SubMesh) -> float:
    """Score how likely an imported PAC object maps back to an original slot."""
    imp_center = tuple((mn + mx) * 0.5 for mn, mx in zip(*_compute_bbox(imported_sm.vertices)))
    orig_center = tuple((mn + mx) * 0.5 for mn, mx in zip(*_compute_bbox(original_sm.vertices)))
    center_dist = math.dist(imp_center, orig_center)

    vert_ratio = abs(math.log((len(imported_sm.vertices) + 1) / (len(original_sm.vertices) + 1)))
    face_ratio = abs(math.log((len(imported_sm.faces) + 1) / (len(original_sm.faces) + 1)))
    return center_dist + vert_ratio * 0.75 + face_ratio * 0.75

def _merge_partial_pac_import(
    original_mesh: ParsedMesh,
    imported_mesh: ParsedMesh,
) -> ParsedMesh:
    """Merge a partial PAC OBJ import onto the original submesh set by name.

    Blender exports sometimes omit hidden or unselected PAC objects. In that
    case named OBJ exports are treated as the user's authoritative visible
    part set: original PAC draw slots that are not present in the OBJ become
    empty placeholders so they do not silently reappear in game.
    """
    if len(imported_mesh.submeshes) >= len(original_mesh.submeshes):
        return imported_mesh

    original_names = [sm.name for sm in original_mesh.submeshes]
    imported_by_name: dict[str, SubMesh] = {}
    unknown_named: list[SubMesh] = []
    unnamed: list[SubMesh] = []

    for sm in imported_mesh.submeshes:
        if sm.name:
            if sm.name in original_names:
                if sm.name in imported_by_name:
                    raise ValueError(
                        f"PAC import contains duplicate submesh name '{sm.name}'. "
                        "Keep unique object names when exporting OBJ from Blender."
                    )
                imported_by_name[sm.name] = copy.deepcopy(sm)
            else:
                unknown_named.append(copy.deepcopy(sm))
        else:
            unnamed.append(copy.deepcopy(sm))

    heuristic_by_name: dict[str, SubMesh] = {}
    unmatched_originals = [
        copy.deepcopy(sm)
        for sm in original_mesh.submeshes
        if sm.name not in imported_by_name
    ]
    for imported_unknown in sorted(unknown_named, key=lambda sm: len(sm.vertices), reverse=True):
        if not unmatched_originals:
            raise ValueError(
                "PAC import contains more renamed submeshes than the original mesh can match."
            )
        best_original = min(
            unmatched_originals,
            key=lambda original_sm: _pac_submesh_match_score(imported_unknown, original_sm),
        )
        imported_unknown.name = best_original.name
        if not imported_unknown.material:
            imported_unknown.material = best_original.material
        if not imported_unknown.texture:
            imported_unknown.texture = best_original.texture
        heuristic_by_name[best_original.name] = imported_unknown
        unmatched_originals = [sm for sm in unmatched_originals if sm.name != best_original.name]

    obj_is_authoritative = bool(imported_by_name)
    dropped_names: list[str] = []
    merged_submeshes: list[SubMesh] = []
    unnamed_iter = iter(unnamed)
    used_named = 0
    for original_sm in original_mesh.submeshes:
        replacement = imported_by_name.get(original_sm.name)
        if replacement is None:
            replacement = heuristic_by_name.get(original_sm.name)
        if replacement is not None:
            if not replacement.material:
                replacement.material = original_sm.material
            if not replacement.texture:
                replacement.texture = original_sm.texture
            merged_submeshes.append(replacement)
            used_named += 1
            continue

        if obj_is_authoritative:
            placeholder = copy.deepcopy(original_sm)
            placeholder.vertices = []
            placeholder.uvs = []
            placeholder.normals = []
            placeholder.faces = []
            placeholder.bone_indices = []
            placeholder.bone_weights = []
            placeholder.source_vertex_offsets = []
            placeholder.source_vertex_map = []
            placeholder.source_index_count = 0
            placeholder.vertex_count = 0
            placeholder.face_count = 0
            merged_submeshes.append(placeholder)
            dropped_names.append(original_sm.name)
            continue

        try:
            fallback = next(unnamed_iter)
        except StopIteration:
            merged_submeshes.append(copy.deepcopy(original_sm))
        else:
            if not fallback.material:
                fallback.material = original_sm.material
            if not fallback.texture:
                fallback.texture = original_sm.texture
            merged_submeshes.append(fallback)

    try:
        extra_unnamed = next(unnamed_iter)
    except StopIteration:
        extra_unnamed = None
    if extra_unnamed is not None:
        raise ValueError(
            "PAC import contains extra unnamed submeshes that could not be matched to the original mesh."
        )

    if (
        not obj_is_authoritative
        and used_named == 0
        and imported_mesh.submeshes
        and len(imported_mesh.submeshes) != len(original_mesh.submeshes)
    ):
        raise ValueError(
            "PAC import only contained a partial mesh without recognizable original submesh names."
        )

    if dropped_names:
        logger.info(
            "PAC OBJ import is authoritative; emitting %d empty placeholder submesh(es): %s",
            len(dropped_names),
            ", ".join(dropped_names),
        )

    merged = copy.deepcopy(imported_mesh)
    merged.submeshes = merged_submeshes
    merged.total_vertices = sum(len(sm.vertices) for sm in merged_submeshes)
    merged.total_faces = sum(len(sm.faces) for sm in merged_submeshes)
    merged.has_uvs = any(sm.uvs for sm in merged_submeshes)
    merged.has_bones = any(sm.bone_indices for sm in merged_submeshes)
    return merged

#: Bits of the normal u32 that belong to the tangent frame, not to the normal:
#: the tangent's y component in bits 0-9 and the bitangent handedness in bit 31.
#: Authoring a normal must carry them across untouched.
_PAC_NORMAL_FOREIGN_BITS = 0x800003FF
#: Bit 30 is the sign of the reconstructed z, so it is part of the normal.
_PAC_NORMAL_Z_SIGN_BIT = 0x40000000


def _pack_pac_normal(normal: tuple[float, float, float], existing_packed: int = 0) -> int:
    """Pack a float normal into the PAC lane, leaving the tangent alone.

    The lane is not three packed components. The game stores only x and y, in
    bits 10-29, reconstructs z on the unit sphere, and takes its sign from bit
    30. Bits 0-9 hold the tangent's y component and bit 31 the bitangent
    handedness, so both are copied from ``existing_packed``: writing the normal's
    z into bits 0-9, as this used to, silently rewrote part of the tangent frame
    and made the mesh light incorrectly under a normal map.

    A z of exactly zero leaves the sign bit as it found it, because the sign of
    zero is not information this function has.
    """

    def _enc(value: float) -> int:
        value = max(-1.0, min(1.0, value))
        return max(0, min(1023, round((value + 1.0) * 511.5)))

    nx, ny, nz = normal
    length = math.hypot(nx, ny, nz)
    if math.isfinite(length) and (1e-8 < length < 0.99 or (length > 1.01 and nz)):
        # z comes back from x and y, so a shorter or longer vector would change direction.
        # A stored x and y longer than 1 read back with z at 0: those keep their own bits.
        nx, ny, nz = nx / length, ny / length, nz / length
    packed = (_enc(nx) << 10) | (_enc(ny) << 20)
    if nz < 0.0:
        sign = _PAC_NORMAL_Z_SIGN_BIT
    elif nz > 0.0:
        sign = 0
    else:
        sign = existing_packed & _PAC_NORMAL_Z_SIGN_BIT
    return (existing_packed & _PAC_NORMAL_FOREIGN_BITS) | packed | sign

def _choose_pac_donor_indices(orig_sm: SubMesh, new_sm: SubMesh) -> list[int]:
    """Choose the closest original PAC vertex record to clone for each new vertex."""
    if not orig_sm.vertices:
        return [0] * len(new_sm.vertices)

    exact_map: dict[tuple[int, int, int], list[int]] = {}
    for orig_idx, pos in enumerate(orig_sm.vertices):
        key = (round(pos[0] * 100000), round(pos[1] * 100000), round(pos[2] * 100000))
        exact_map.setdefault(key, []).append(orig_idx)

    sidecar_source_map = (
        list(getattr(new_sm, "source_vertex_map", ()) or ())
        if source_vertex_map_is_target_donor_lineage(orig_sm, new_sm)
        else []
    )
    donor_indices: list[int] = []
    unmatched: list[int] = []
    np = _np_module()
    for vertex_index, new_pos in enumerate(new_sm.vertices):
        if vertex_index < len(sidecar_source_map):
            mapped_index = int(sidecar_source_map[vertex_index])
            if 0 <= mapped_index < len(orig_sm.vertices):
                donor_indices.append(mapped_index)
                continue

        key = (round(new_pos[0] * 100000), round(new_pos[1] * 100000), round(new_pos[2] * 100000))
        exact_hits = exact_map.get(key)
        if exact_hits:
            donor_indices.append(exact_hits[0])
            continue

        if np is not None:
            unmatched.append(vertex_index)
            donor_indices.append(0)
            continue

        best_idx = 0
        best_dist = float("inf")
        for orig_idx, orig_pos in enumerate(orig_sm.vertices):
            dx = new_pos[0] - orig_pos[0]
            dy = new_pos[1] - orig_pos[1]
            dz = new_pos[2] - orig_pos[2]
            dist_sq = dx * dx + dy * dy + dz * dz
            if dist_sq < best_dist:
                best_dist = dist_sq
                best_idx = orig_idx
        donor_indices.append(best_idx)

    if unmatched:
        # The scalar arithmetic and first-index ties of the loop above, for all of them together.
        nearest = nearest_point_indices([new_sm.vertices[index] for index in unmatched], orig_sm.vertices)
        for vertex_index, donor_index in zip(unmatched, nearest, strict=True):
            donor_indices[vertex_index] = donor_index
    return donor_indices


def _pac_needs_full_rebuild(original_mesh: ParsedMesh, working_mesh: ParsedMesh) -> bool:
    """Return True when the PAC import changed topology or needs a fresh serializer."""
    if len(original_mesh.submeshes) != len(working_mesh.submeshes):
        return True

    for orig_sm, new_sm in zip(original_mesh.submeshes, working_mesh.submeshes):
        if len(orig_sm.vertices) != len(new_sm.vertices):
            return True
        if len(orig_sm.faces) != len(new_sm.faces) or pac_skin_weights_changed(orig_sm, new_sm):
            return True
        if orig_sm.source_vertex_stride < 12:
            return True
        if len(orig_sm.source_vertex_offsets) != len(orig_sm.vertices):
            return True
        if orig_sm.source_descriptor_offset < 0:
            return True
    return False


def _exact_pac_skin_weight_targets(mesh: ParsedMesh) -> frozenset[int]:
    """Return LOD0 parts explicitly owned by the exact skin-weight operation."""

    targets: set[int] = set()
    for operation in mesh_edit_operations_from_dicts(
        getattr(mesh, "_cdmw_edit_operations", ()) or ()
    ):
        if (
            str(operation.operation or "").strip().casefold()
            == "replace_skin_weights_same_count"
            and int(operation.lod_index) == 0
            and int(operation.submesh_index) >= 0
        ):
            targets.add(int(operation.submesh_index))
    return frozenset(targets)


def _require_exact_pac_skin_target(
    original: SubMesh,
    updated: SubMesh,
    original_data: bytes,
    *,
    submesh_index: int,
) -> tuple[int, ...]:
    """Validate the immutable record map used by the lane-only skin patch."""

    original_vertices = tuple(original.vertices or ())
    updated_vertices = tuple(updated.vertices or ())
    if not original_vertices or len(updated_vertices) != len(original_vertices):
        raise ValueError(
            f"Exact PAC skin-weight replacement for submesh {submesh_index} requires "
            "an unchanged non-empty vertex count."
        )
    if tuple(updated.faces or ()) != tuple(original.faces or ()):
        raise ValueError(
            f"Exact PAC skin-weight replacement for submesh {submesh_index} requires "
            "unchanged faces."
        )
    identity = tuple(range(len(original_vertices)))
    if tuple(original.source_vertex_map or ()) != identity or tuple(
        updated.source_vertex_map or ()
    ) != identity:
        raise ValueError(
            f"Exact PAC skin-weight replacement for submesh {submesh_index} requires "
            "the original one-to-one LOD0 source map."
        )
    if (
        int(original.source_vertex_stride or 0) != 40
        or int(updated.source_vertex_stride or 0) != 40
        or str(original.source_skin_weight_layout or "") != PAC_SKIN_WEIGHT_LAYOUT
        or str(updated.source_skin_weight_layout or "") != PAC_SKIN_WEIGHT_LAYOUT
    ):
        raise ValueError(
            f"Exact PAC skin-weight replacement for submesh {submesh_index} requires "
            "the proven 40-byte pac_slot_u10x6 layout."
        )
    if tuple(updated.source_bone_palette or ()) != tuple(
        original.source_bone_palette or ()
    ):
        raise ValueError(
            f"Exact PAC skin-weight replacement for submesh {submesh_index} changed "
            "the source bone palette."
        )
    original_offsets = tuple(
        int(value) for value in original.source_vertex_offsets or ()
    )
    updated_offsets = tuple(int(value) for value in updated.source_vertex_offsets or ())
    if updated_offsets != original_offsets or len(original_offsets) != len(
        original_vertices
    ):
        raise ValueError(
            f"Exact PAC skin-weight replacement for submesh {submesh_index} requires "
            "every original vertex-record offset."
        )
    if any(
        offset < 0 or offset + 40 > len(original_data)
        for offset in original_offsets
    ):
        raise ValueError(
            f"Exact PAC skin-weight replacement for submesh {submesh_index} references "
            "a vertex record outside the source file."
        )
    if not pac_skin_export_enabled(original, updated, submesh_index):
        raise ValueError(
            f"Exact PAC skin-weight replacement for submesh {submesh_index} requires "
            "complete skin-weight rows."
        )
    return original_offsets


def _patch_exact_pac_skin_weights(
    original_mesh: ParsedMesh,
    working_mesh: ParsedMesh,
    original_data: bytes,
    base_data: bytes,
    targets: frozenset[int],
) -> bytes:
    """Patch only the six proven PAC slot and weight lanes for exact LOD0 edits."""

    if len(base_data) != len(original_data):
        raise ValueError(
            "Exact PAC skin-weight replacement requires an in-place base rebuild "
            "of unchanged size."
        )
    original_submeshes = tuple(original_mesh.submeshes or ())
    updated_submeshes = tuple(working_mesh.submeshes or ())
    if len(original_submeshes) != len(updated_submeshes):
        raise ValueError(
            "Exact PAC skin-weight replacement cannot change the submesh count."
        )
    invalid_targets = sorted(
        index for index in targets if not 0 <= index < len(original_submeshes)
    )
    if invalid_targets:
        raise ValueError(
            "Exact PAC skin-weight replacement references missing submesh(es): "
            + ", ".join(str(index) for index in invalid_targets)
            + "."
        )

    record_owners: dict[int, list[tuple[int, int]]] = {}
    for owner_submesh_index, submesh in enumerate(original_submeshes):
        for owner_vertex_index, raw_offset in enumerate(
            tuple(submesh.source_vertex_offsets or ())
        ):
            try:
                offset = int(raw_offset)
            except (TypeError, ValueError, OverflowError):
                continue
            record_owners.setdefault(offset, []).append(
                (owner_submesh_index, owner_vertex_index)
            )

    output = bytearray(base_data)
    lane_updates: dict[int, bytes] = {}
    for submesh_index in sorted(targets):
        original = original_submeshes[submesh_index]
        updated = updated_submeshes[submesh_index]
        offsets = _require_exact_pac_skin_target(
            original,
            updated,
            original_data,
            submesh_index=submesh_index,
        )
        for vertex_index, record_offset in enumerate(offsets):
            record_before = bytes(output[record_offset : record_offset + 40])
            record_after = bytearray(record_before)
            patch_pac_vertex_skin(
                record_after,
                updated,
                vertex_index,
                submesh_index,
            )
            changed_record_bytes = {
                index
                for index, (before, after) in enumerate(
                    zip(record_before, record_after)
                )
                if before != after
            }
            if any(index < 20 or index >= 34 for index in changed_record_bytes):
                raise ValueError(
                    f"Exact PAC skin-weight replacement for submesh {submesh_index} "
                    f"vertex {vertex_index} attempted to change a protected "
                    "record byte."
                )
            desired_lanes = bytes(record_after[20:34])
            previous = lane_updates.get(record_offset)
            if previous is not None and previous != desired_lanes:
                raise ValueError(
                    "Exact PAC skin-weight replacement produced conflicting edits for "
                    f"shared source vertex record {record_offset}."
                )
            if desired_lanes != original_data[record_offset + 20 : record_offset + 34]:
                unowned = [
                    (owner_submesh, owner_vertex)
                    for owner_submesh, owner_vertex in record_owners.get(
                        record_offset, ()
                    )
                    if owner_submesh not in targets
                ]
                if unowned:
                    owner_submesh, owner_vertex = unowned[0]
                    raise ValueError(
                        "Exact PAC skin-weight replacement cannot change shared source "
                        f"vertex record {record_offset}; it is also used by unedited "
                        f"submesh {owner_submesh} vertex {owner_vertex}."
                    )
            lane_updates[record_offset] = desired_lanes

    for record_offset, desired_lanes in lane_updates.items():
        output[record_offset + 20 : record_offset + 34] = desired_lanes
    return bytes(output)


def _build_pac_with_exact_skin_weights(
    original_mesh: ParsedMesh,
    working_mesh: ParsedMesh,
    original_data: bytes,
    targets: frozenset[int],
) -> bytes:
    """Compose same-count geometry output with an exact lane-only skin patch."""

    geometry_mesh = copy.deepcopy(working_mesh)
    for submesh_index in sorted(targets):
        if not 0 <= submesh_index < len(
            original_mesh.submeshes
        ) or not 0 <= submesh_index < len(
            geometry_mesh.submeshes
        ):
            raise ValueError(
                "Exact PAC skin-weight replacement references missing submesh "
                f"{submesh_index}."
            )
        original = original_mesh.submeshes[submesh_index]
        geometry = geometry_mesh.submeshes[submesh_index]
        geometry.bone_indices = copy.deepcopy(original.bone_indices)
        geometry.bone_weights = copy.deepcopy(original.bone_weights)

    if list(geometry_mesh.submeshes or ()) == list(original_mesh.submeshes or ()):
        base_data = original_data
    else:
        if _pac_needs_full_rebuild(original_mesh, geometry_mesh):
            raise ValueError(
                "Exact PAC skin-weight replacement cannot be combined with a full "
                "PAC rebuild."
            )
        base_data = _build_pac_in_place(original_mesh, geometry_mesh, original_data)
    return _patch_exact_pac_skin_weights(
        original_mesh,
        working_mesh,
        original_data,
        base_data,
        targets,
    )


def _pac_in_place_bounds(original: SubMesh, edited: SubMesh):
    minimum, extent = original.source_bbox_min, original.source_bbox_extent
    if original.vertices == edited.vertices or all(
        math.isfinite(value) and minimum[axis] <= value <= minimum[axis] + extent[axis]
        for vertex in edited.vertices for axis, value in enumerate(vertex)
    ):
        return minimum, extent
    # A descriptor is shared across LODs. Expand its old range; do not shrink
    # it to LOD0 and thereby discard the range used by the other levels.
    low, high = _compute_bbox([
        *edited.vertices, minimum, tuple(a + b for a, b in zip(minimum, extent)),
    ])
    # Quantize against the exact f32 bounds that the decoder will read.
    low = struct.unpack("<3f", struct.pack("<3f", *low))
    span = struct.unpack("<3f", struct.pack("<3f", *(high[i] - low[i] for i in range(3))))
    return low, span


def _preserve_pac_lower_lod_positions(original_data, mesh, bounds, vertex_updates):
    """Compensate shared bounds with position-only writes to proven lower LODs."""
    if not bounds:
        return
    sections = _parse_par_sections(original_data)
    section_map = {section["index"]: section for section in sections}
    sec0 = section_map.get(0)
    if sec0 is None:
        raise ValueError("PAC bounds expansion cannot locate the shared LOD descriptors.")
    lod_count = original_data[sec0["offset"] + 4]
    if lod_count > 4:
        raise ValueError(f"This PAC declares {lod_count} LODs; CDMW can only adjust PAC bounds with at most 4.")
    lod0_section_index = _pac_lod0_section_index(sections, lod_count)
    descriptors = _validated_pac_descriptor_prefix(
        _find_pac_descriptors(original_data, sec0["offset"], sec0["size"], lod_count),
        sections, filename=mesh.path, lod_count=lod_count,
    )
    for lod in range(1, lod_count):
        required = {desc.descriptor_offset for desc in descriptors
                    if desc.descriptor_offset in bounds and desc.vertex_counts[lod]}
        if not required:
            continue
        section = section_map.get(lod0_section_index - lod)
        if section is None:
            raise ValueError(f"PAC bounds expansion cannot prove LOD{lod} vertex ownership.")
        lower = _parse_pac_geometry_section(original_data, mesh.path, descriptors, section, lod)
        covered = set()
        updates = {}
        for part in lower.submeshes:
            changed = bounds.get(part.source_descriptor_offset)
            if changed is not None:
                covered.add(part.source_descriptor_offset)
            for position, offset in zip(part.vertices, part.source_vertex_offsets, strict=True):
                payload = bytearray(original_data[offset:offset + part.source_vertex_stride])
                if changed is not None:
                    minimum, extent = changed
                    packed = tuple(_quantize_pac_u16(position[i], minimum[i], extent[i]) for i in range(3))
                    actual = tuple(minimum[i] + packed[i] / 32767.0 * extent[i] for i in range(3))
                    # Fail closed on clamping or unsupported ranges. The only
                    # allowed movement is half a step of the new quantization.
                    if any(abs(a - b) > abs(extent[i]) / 65534.0 + 1e-10
                           for i, (a, b) in enumerate(zip(actual, position))):
                        raise ValueError(f"PAC bounds expansion cannot preserve LOD{lod} position precision.")
                    struct.pack_into("<3H", payload, 0, *packed)
                payload = bytes(payload)
                if offset in updates and updates[offset] != payload:
                    raise ValueError("PAC bounds expansion changes a shared lower-LOD vertex inconsistently.")
                updates[offset] = payload
        if required - covered:
            raise ValueError(f"PAC bounds expansion cannot prove all LOD{lod} vertex records.")
        for offset, payload in updates.items():
            if offset in vertex_updates and vertex_updates[offset] != payload:
                raise ValueError("PAC bounds expansion overlaps another edited LOD.")
            vertex_updates[offset] = payload


def widen_pac_part_bounds(original_mesh: ParsedMesh, edited_mesh: ParsedMesh, original_data: bytes,
                          submesh_indices: Sequence[int]) -> bytes:
    """The same file with room in the named parts' bounds for the edited positions.

    Every stored vertex keeps its place at every LOD, to half a step of the wider
    range, which is what a same-count edit outside the bounds does as well.
    """
    result = bytearray(original_data)
    updates: dict[int, bytes] = {}
    changed_bounds = {}
    for index in submesh_indices:
        original = original_mesh.submeshes[index]
        bmin, extent = _pac_in_place_bounds(original, edited_mesh.submeshes[index])
        _patch_pac_descriptor_bounds(result, original.source_descriptor_offset, bmin, extent)
        if original.source_lod_count > 1:
            changed_bounds[original.source_descriptor_offset] = (bmin, extent)
        for vertex, offset in zip(original.vertices, original.source_vertex_offsets, strict=True):
            record = bytearray(original_data[offset:offset + original.source_vertex_stride])
            struct.pack_into("<3H", record, 0, *(
                _quantize_pac_u16(vertex[axis], bmin[axis], extent[axis]) for axis in range(3)))
            if updates.setdefault(offset, bytes(record)) != record:
                raise ValueError("PAC bounds expansion changes a shared vertex record inconsistently.")
    _preserve_pac_lower_lod_positions(original_data, original_mesh, changed_bounds, updates)
    for offset, record in updates.items():
        result[offset:offset + len(record)] = record
    return bytes(result)


def _pac_stored_face_slots(orig_sm: SubMesh, sm_idx: int) -> list[int]:
    """Return the stored triple number of each parsed face of ``orig_sm``.

    The parser drops collapsed and out-of-range triples, so parsed face ``j`` is
    triple ``j`` only when nothing was dropped. Refuse rather than guess when the
    parse did not record where each face is stored.
    """
    faces = list(orig_sm.faces or ())
    slots = list(getattr(orig_sm, "source_face_slots", ()) or ())
    if len(slots) == len(faces):
        return slots
    if not slots and int(orig_sm.source_index_count or 0) == len(faces) * 3:
        return list(range(len(faces)))
    raise ValueError(
        f"PAC submesh {sm_idx} has stored triangles the parser skipped and no record of "
        "where each face is stored, so its faces cannot be rewritten in place."
    )


def _build_pac_in_place(
    original_mesh: ParsedMesh,
    working_mesh: ParsedMesh,
    original_data: bytes,
) -> bytes:
    """Patch a PAC binary in place while preserving its existing layout."""
    result = bytearray(original_data)
    vertex_updates: dict[int, bytes] = {}
    index_updates: dict[int, bytes] = {}
    changed_bounds = {}

    for sm_idx, (orig_sm, new_sm) in enumerate(zip(original_mesh.submeshes, working_mesh.submeshes)):
        if len(orig_sm.vertices) != len(new_sm.vertices):
            raise ValueError(
                f"PAC submesh {sm_idx} changed vertex count "
                f"({len(orig_sm.vertices)} -> {len(new_sm.vertices)}). "
                "Keep the same topology when importing OBJ for PAC meshes."
            )
        if len(orig_sm.faces) != len(new_sm.faces):
            raise ValueError(
                f"PAC submesh {sm_idx} changed face count "
                f"({len(orig_sm.faces)} -> {len(new_sm.faces)}). "
                "Keep the same topology when importing OBJ for PAC meshes."
            )
        if orig_sm.source_vertex_stride < 12:
            raise ValueError(
                f"PAC submesh {sm_idx} is missing source vertex metadata and cannot be rebuilt safely."
            )

        bmin, extent = _pac_in_place_bounds(orig_sm, new_sm)
        bounds_changed = (bmin, extent) != (orig_sm.source_bbox_min, orig_sm.source_bbox_extent)
        if bounds_changed:
            _patch_pac_descriptor_bounds(result, orig_sm.source_descriptor_offset, bmin, extent)
            if orig_sm.source_lod_count > 1:
                changed_bounds[orig_sm.source_descriptor_offset] = (bmin, extent)

        new_uvs = new_sm.uvs if len(new_sm.uvs) == len(new_sm.vertices) else []
        new_normals = (
            new_sm.normals
            if len(new_sm.normals) == len(new_sm.vertices)
            else _compute_smooth_normals(new_sm.vertices, new_sm.faces)
        )
        clean_shading_records = bool(
            getattr(new_sm, "clean_donor_shading_records", False)
            or getattr(working_mesh, "clean_donor_shading_records", False)
        )

        for vi, rec_off in enumerate(orig_sm.source_vertex_offsets):
            if rec_off < 0 or rec_off + orig_sm.source_vertex_stride > len(result):
                raise ValueError(
                    f"PAC vertex record {vi} for submesh {sm_idx} points outside the file."
                )

            rec = bytearray(result[rec_off:rec_off + orig_sm.source_vertex_stride])
            if clean_shading_records:
                if len(rec) >= 8:
                    struct.pack_into("<H", rec, 6, 0)
                if len(rec) >= 28 and (len(rec) <= PAC_SKIN_GATE_OFFSET
                        or rec[PAC_SKIN_GATE_OFFSET] & PAC_SKIN_GATE_MASK == PAC_SKIN_GATE_DISABLED):
                    # Bytes 20-27 are the six packed skin slots, not shading state -- see
                    # PAC_SKIN_SLOT_GROUPS. Zeroing them leaves the weight bytes alone, so the
                    # record reads back as rigidly bound to palette slot 0. That is deliberate
                    # for an imported static mesh, whose donor weights address vertices that no
                    # longer exist; where the caller does author skin rows, the full rebuild
                    # rewrites these lanes afterwards.
                    rec[20:28] = b"\x00" * 8
            vx, vy, vz = new_sm.vertices[vi]
            if bounds_changed or new_sm.vertices[vi] != orig_sm.vertices[vi]:
                struct.pack_into(
                    "<HHH", rec, 0,
                    _quantize_pac_u16(vx, bmin[0], extent[0]),
                    _quantize_pac_u16(vy, bmin[1], extent[1]),
                    _quantize_pac_u16(vz, bmin[2], extent[2]),
                )

            if new_uvs:
                rec[8:12] = _pack_pac_uv(new_uvs[vi], sm_idx, vi)

            if len(rec) >= 20:
                existing_normal = struct.unpack_from("<I", rec, 16)[0]
                struct.pack_into(
                    "<I",
                    rec,
                    16,
                    _pack_pac_normal(
                        new_normals[vi],
                        0 if clean_shading_records else existing_normal,
                    ),
                )

            payload = bytes(rec)
            prev = vertex_updates.get(rec_off)
            if prev is not None and prev != payload:
                raise ValueError(
                    "PAC import edited a shared vertex buffer inconsistently across submeshes. "
                    "Apply the same change to every linked PAC submesh before reimport."
                )
            vertex_updates[rec_off] = payload

        # Exclusions leave degenerate records between retained faces. A
        # position-only edit must preserve those slots instead of compacting
        # visible faces over them and duplicating the remaining source draws.
        if orig_sm.source_index_offset >= 0 and orig_sm.faces != new_sm.faces:
            face_slots = _pac_stored_face_slots(orig_sm, sm_idx)
            for fi, (a, b, c) in enumerate(new_sm.faces):
                if a >= len(new_sm.vertices) or b >= len(new_sm.vertices) or c >= len(new_sm.vertices):
                    raise ValueError(f"PAC face {fi} in submesh {sm_idx} references an out-of-range vertex.")
                face_off = orig_sm.source_index_offset + face_slots[fi] * 6
                if face_off + 6 > len(result):
                    raise ValueError(
                        f"PAC face record {fi} for submesh {sm_idx} points outside the file."
                    )
                payload = struct.pack("<HHH", a, b, c)
                prev = index_updates.get(face_off)
                if prev is not None and prev != payload:
                    raise ValueError(
                        "PAC import edited a shared index buffer inconsistently across submeshes."
                    )
                index_updates[face_off] = payload

    _preserve_pac_lower_lod_positions(original_data, original_mesh, changed_bounds, vertex_updates)
    for rec_off, payload in vertex_updates.items():
        result[rec_off:rec_off + len(payload)] = payload
    for face_off, payload in index_updates.items():
        result[face_off:face_off + len(payload)] = payload

    logger.info(
        "Built PAC %s with in-place patching: %d submeshes, %d verts, %d faces",
        working_mesh.path,
        len(working_mesh.submeshes),
        sum(len(sm.vertices) for sm in working_mesh.submeshes),
        sum(len(sm.faces) for sm in working_mesh.submeshes),
    )
    return bytes(result)


def _pac_descriptor_record_length(desc: object) -> int:
    return _parser_descriptor_record_length(int(getattr(desc, "stored_lod_count", 0) or 0))


PAC_NAME_MAX_LENGTH = 120


def _length_prefixed_ascii(value: object, fallback: str) -> bytes:
    """Encode a PAC part or material name, refusing what would not read back as written."""
    text = str(value or "").strip() or fallback
    try:
        encoded = text.encode("ascii")
    except UnicodeEncodeError:
        raise ValueError(
            f"PAC part name {text!r} contains characters other than plain ASCII; rename it before export."
        ) from None
    if any(not 32 <= value < 127 for value in encoded):
        raise ValueError(f"PAC part name {text!r} contains control characters; rename it before export.")
    if len(encoded) > PAC_NAME_MAX_LENGTH:
        raise ValueError(
            f"PAC part name {text[:40]!r}... is {len(encoded)} characters long; "
            f"the limit is {PAC_NAME_MAX_LENGTH}. Rename it before export."
        )
    return bytes([len(encoded)]) + encoded


def _append_pac_cloned_descriptors(
    sec0_data: bytearray,
    *,
    sec0_offset: int,
    descriptors: list[object],
    clone_descriptor_sources: Sequence[int],
    clone_descriptor_names: Sequence[str] = (),
) -> list[object]:
    """Put copies of part records behind the file's last one, and count them.

    The game reads as many records as the count says and takes what follows for other
    data, so a record at the end of the metadata would never be drawn.
    """
    if not clone_descriptor_sources:
        return list(descriptors)
    planned = list(descriptors)
    count_at = 5 + 8 * int(sec0_data[4])
    if struct.unpack_from("<H", sec0_data, count_at)[0] != len(descriptors):
        raise ValueError("This .pac file cannot get more parts, because CDMW cannot read its list of parts.")
    insert_at = max(int(desc.descriptor_offset) - int(sec0_offset) + _pac_descriptor_record_length(desc)
                    for desc in descriptors)
    struct.pack_into("<H", sec0_data, count_at, len(descriptors) + len(clone_descriptor_sources))
    for clone_ordinal, raw_source_index in enumerate(clone_descriptor_sources, start=1):
        try:
            source_index = int(raw_source_index)
        except (TypeError, ValueError):
            raise ValueError(f"PAC cloned draw section {clone_ordinal} has an invalid descriptor source.")
        if source_index < 0 or source_index >= len(descriptors):
            raise ValueError(f"PAC cloned draw section {clone_ordinal} references missing descriptor {source_index}.")
        source_desc = descriptors[source_index]
        rel_desc_off = int(getattr(source_desc, "descriptor_offset", -1)) - int(sec0_offset)
        desc_len = _pac_descriptor_record_length(source_desc)
        if rel_desc_off < 0 or rel_desc_off + desc_len > len(sec0_data):
            raise ValueError(f"PAC descriptor {source_index} cannot be cloned from section 0.")
        desc_bytes = bytes(sec0_data[rel_desc_off:rel_desc_off + desc_len])
        override_name = ""
        if clone_ordinal - 1 < len(clone_descriptor_names):
            override_name = str(clone_descriptor_names[clone_ordinal - 1] or "").strip()
        source_name = str(getattr(source_desc, "name", "") or f"clone_{source_index}").strip()
        source_material = str(getattr(source_desc, "material", "") or source_name).strip()
        if override_name:
            name = override_name
            material = override_name
        else:
            suffix = f"_clone{clone_ordinal}"
            name = f"{source_name}{suffix}"
            material = source_material
        prefix = _length_prefixed_ascii(name, f"clone_{clone_ordinal}")
        prefix += _length_prefixed_ascii(material, f"material_{source_index}")
        clone_desc_rel_off = insert_at + len(prefix)
        sec0_data[insert_at:insert_at] = prefix + desc_bytes
        insert_at = clone_desc_rel_off + len(desc_bytes)
        cloned_desc = copy.copy(source_desc)
        cloned_desc.name = name
        cloned_desc.material = material
        cloned_desc.descriptor_offset = sec0_offset + clone_desc_rel_off
        planned.append(cloned_desc)
    return planned


def _build_pac_output_descriptors(
    sec0_data: bytearray,
    *,
    sec0_offset: int,
    descriptors: list[object],
    descriptor_source_indices: Sequence[int],
    descriptor_names: Sequence[str] = (),
) -> list[object]:
    planned: list[object] = []
    stored_lod_count = int(sec0_data[4]) if len(sec0_data) >= 5 else 0
    descriptor_table_start = 5 + max(0, stored_lod_count) * 8
    descriptor_table_start = max(5, min(descriptor_table_start, len(sec0_data)))
    rebuilt_sec0 = bytearray(sec0_data[:descriptor_table_start])
    for output_index, raw_source_index in enumerate(tuple(descriptor_source_indices or ())):
        try:
            source_index = int(raw_source_index)
        except (TypeError, ValueError):
            raise ValueError(f"PAC output draw section {output_index} has an invalid descriptor source.")
        if source_index < 0 or source_index >= len(descriptors):
            raise ValueError(f"PAC output draw section {output_index} references missing descriptor {source_index}.")
        source_desc = descriptors[source_index]
        rel_desc_off = int(getattr(source_desc, "descriptor_offset", -1)) - int(sec0_offset)
        desc_len = _pac_descriptor_record_length(source_desc)
        if rel_desc_off < 0 or rel_desc_off + desc_len > len(sec0_data):
            raise ValueError(f"PAC descriptor {source_index} cannot be copied from section 0.")
        raw_name = ""
        if output_index < len(descriptor_names):
            raw_name = str(descriptor_names[output_index] or "").strip()
        source_name = str(getattr(source_desc, "name", "") or f"section_{output_index}").strip()
        source_material = str(getattr(source_desc, "material", "") or source_name).strip()
        name = raw_name or source_name
        material = raw_name or source_material
        prefix = _length_prefixed_ascii(name, f"section_{output_index}")
        prefix += _length_prefixed_ascii(material, f"material_{output_index}")
        desc_rel_off = len(rebuilt_sec0) + len(prefix)
        rebuilt_sec0.extend(prefix)
        rebuilt_sec0.extend(sec0_data[rel_desc_off:rel_desc_off + desc_len])
        cloned_desc = copy.copy(source_desc)
        cloned_desc.name = name
        cloned_desc.material = material
        cloned_desc.descriptor_offset = sec0_offset + desc_rel_off
        planned.append(cloned_desc)
    sec0_data[:] = rebuilt_sec0
    return planned


def _pac_lod_submesh_variant(submesh: SubMesh, target_face_count: int = 0) -> SubMesh:
    """Return ``submesh``'s full geometry for writing at a lower LOD slot.

    CDMW has no decimator. Keeping every Nth triangle of LOD0 is not a lower
    LOD: it leaves holes in the surface. A rebuilt part whose geometry changed
    therefore carries its complete LOD0 geometry at every stored LOD;
    ``target_face_count`` is kept only for compatible callers and is ignored.
    """
    del target_face_count
    variant = copy.copy(submesh)
    variant.vertices = list(getattr(submesh, "vertices", ()) or [])
    variant.uvs = list(getattr(submesh, "uvs", ()) or [])
    variant.normals = list(getattr(submesh, "normals", ()) or [])
    variant.faces = list(getattr(submesh, "faces", ()) or [])
    variant.source_vertex_map = list(range(len(variant.vertices)))
    variant.vertex_count = len(variant.vertices)
    variant.face_count = len(variant.faces)
    return variant


def _pac_lod_variants_for_submesh(new_sm: SubMesh, desc: object, stored_lod_count: int) -> list[SubMesh]:
    """LOD0 geometry for every stored LOD of a rebuilt part (see ``_pac_lod_submesh_variant``)."""
    del desc
    if not list(getattr(new_sm, "faces", ()) or []):
        return []
    variant = _pac_lod_submesh_variant(new_sm)
    return [variant for _ in range(max(1, int(stored_lod_count)))]


def _pac_submesh_channels_unchanged(original: SubMesh, edited: SubMesh) -> bool:
    """Only bypass rebuilding when every authored channel still matches."""
    return all(
        list(getattr(original, channel)) == list(getattr(edited, channel))
        for channel in ("vertices", "faces", "normals", "uvs", "tangents",
                        "bone_indices", "bone_weights", "source_bone_palette")
    ) and all(
        getattr(original, field) == getattr(edited, field)
        for field in ("name", "material", "texture", "source_skin_weight_layout")
    )


def _pac_part_descriptor_indices(original_mesh: ParsedMesh, descriptors: list[object]) -> list[int]:
    """Map each parsed part to the descriptor it was read from.

    The parser leaves out descriptors without live geometry at the parsed LOD,
    so parsed part ``i`` is descriptor ``i`` only when nothing was left out.
    Match by the descriptor offset each part records; refuse when that fails.
    """
    by_offset = {int(getattr(desc, "descriptor_offset", -1)): index for index, desc in enumerate(descriptors)}
    mapping: list[int] = []
    for part in original_mesh.submeshes:
        index = by_offset.get(int(getattr(part, "source_descriptor_offset", -1)))
        if index is None:
            mapping = []
            break
        mapping.append(index)
    if mapping and len(set(mapping)) == len(mapping) and mapping == sorted(mapping):
        return mapping
    if not mapping and len(descriptors) == len(original_mesh.submeshes):
        # Parts without recorded descriptor offsets: position is the only identity left.
        return list(range(len(descriptors)))
    raise ValueError(
        "PAC descriptor set does not match the parsed original parts, so this file cannot be rebuilt safely."
    )


def _original_pac_lod_records(original_data, descriptors, sec_by_idx, n_lods, descriptor_indices):
    """Return each listed descriptor's own (vertex bytes, index bytes) for every LOD.

    Refuses when a descriptor's records cannot be proven to belong to it alone.
    """
    wanted = set(descriptor_indices)
    records = {index: [] for index in wanted}
    if not wanted:
        return records
    lod0_section_index = _pac_lod0_section_index(list(sec_by_idx.values()), n_lods)
    for lod in range(n_lods):
        section = sec_by_idx.get(lod0_section_index - lod)
        if section is None:
            raise ValueError(f"PAC LOD {lod} has no geometry section to preserve.")
        vertex_counts = [desc.vertex_counts[lod] if lod < len(desc.vertex_counts) else 0
                         for desc in descriptors]
        index_counts = [desc.index_counts[lod] if lod < len(desc.index_counts) else 0
                        for desc in descriptors]
        vertex_cursor, index_cursor = _find_pac_section_layout(
            original_data, section, descriptors, lod, sum(index_counts))
        index_region = index_cursor
        section_end = section["offset"] + section["size"]
        for index, (vertex_count, index_count) in enumerate(zip(vertex_counts, index_counts)):
            if index in wanted:
                vertex_start = section["offset"] + vertex_cursor
                vertex_end = vertex_start + vertex_count * 40
                index_start = section["offset"] + index_cursor
                index_end = index_start + index_count * 2
                if not (section["offset"] <= vertex_start <= vertex_end <= section["offset"] + index_region
                        <= index_start <= index_end <= section_end <= len(original_data)):
                    raise ValueError(f"PAC part {index} LOD {lod} records exceed their geometry section.")
                indices = original_data[index_start:index_end]
                if any(value >= vertex_count for (value,) in struct.iter_unpack("<H", indices)):
                    raise ValueError(f"PAC part {index} LOD {lod} uses shared or invalid vertex indices; original LOD preservation is unsupported.")
                records[index].append((original_data[vertex_start:vertex_end], indices))
            vertex_cursor += vertex_count * 40
            index_cursor += index_count * 2
    return records


def _preserved_pac_lod_records(original_data, original_mesh, working_mesh, descriptors,
                               sec_by_idx, n_lods, preserved_indices, part_descriptors=None):
    """Retain complete original records, refusing shared or unproven ownership.

    ``preserved_indices`` are part indices, and the result is keyed the same way.
    """
    if part_descriptors is None:
        part_descriptors = list(range(len(original_mesh.submeshes)))
    for index in preserved_indices:
        if type(index) is not int or not 0 <= index < len(original_mesh.submeshes):
            raise ValueError("Invalid PAC part requested for original LOD preservation.")
        original = original_mesh.submeshes[index]
        if (original.source_descriptor_offset != descriptors[part_descriptors[index]].descriptor_offset
                or not _pac_submesh_channels_unchanged(original, working_mesh.submeshes[index])):
            raise ValueError(f"PAC part {index} no longer matches its original descriptor and geometry.")
    by_descriptor = _original_pac_lod_records(
        original_data, descriptors, sec_by_idx, n_lods,
        [part_descriptors[index] for index in preserved_indices])
    return {index: by_descriptor[part_descriptors[index]] for index in preserved_indices}


def _pac_lower_lod_skin_sources(lower_vertices: bytes, lod0_records, bbox_min, bbox_extent) -> list[int]:
    """Map each lower-LOD record to the LOD0 vertex whose new skin row it takes.

    An identical stored position wins; otherwise the nearest LOD0 position.
    """
    def _decode(record) -> tuple[float, float, float]:
        packed = struct.unpack_from("<3H", record, 0)
        return tuple(
            bbox_min[axis] + (packed[axis] / 32767.0) * bbox_extent[axis]
            if abs(bbox_extent[axis]) >= 1e-8 else bbox_min[axis]
            for axis in range(3)
        )

    exact: dict[bytes, int] = {}
    for index, record in enumerate(lod0_records):
        exact.setdefault(bytes(record[0:6]), index)
    lod0_positions = [_decode(record) for record in lod0_records]
    np = _np_module()
    lod0 = np.asarray(lod0_positions, dtype=np.float64) if np is not None and lod0_positions else None
    sources = []
    for offset in range(0, len(lower_vertices) - 39, 40):
        found = exact.get(bytes(lower_vertices[offset:offset + 6]))
        if found is None:
            position = _decode(lower_vertices[offset:offset + 40])
            if lod0 is not None:
                delta = lod0 - np.asarray(position, dtype=np.float64)
                found = int(np.argmin((delta * delta).sum(axis=1)))
            else:
                found = min(range(len(lod0_positions)), key=lambda i: sum(
                    (lod0_positions[i][axis] - position[axis]) ** 2 for axis in range(3)))
        sources.append(found)
    return sources


def _assemble_pac_sections(original_data, sec0_data, lod_payloads, lod_split_bytes, preserved_sections,
                           lod0_section_index: int, n_lods: int) -> bytes:
    """Write the header, section table and LOD offsets around finished section payloads."""
    section_payloads: dict[int, bytes] = {0: bytes(sec0_data)}
    section_payloads.update(lod_payloads)
    section_payloads.update(preserved_sections)

    header = bytearray(original_data[:0x50])
    for slot in range(8):
        struct.pack_into("<I", header, 0x10 + slot * 8, 0)
        struct.pack_into("<I", header, 0x10 + slot * 8 + 4, 0)

    section_offsets = {0: 0x50}
    next_offset = 0x50 + len(section_payloads[0])
    for slot in range(1, 8):
        payload = section_payloads.get(slot)
        if payload is None:
            continue
        section_offsets[slot] = next_offset
        next_offset += len(payload)

    off = 5
    for lod_idx in range(n_lods):
        sec_idx = lod0_section_index - lod_idx
        struct.pack_into("<I", sec0_data, off + lod_idx * 4, section_offsets[sec_idx])
    off += n_lods * 4
    for lod_idx in range(n_lods):
        sec_idx = lod0_section_index - lod_idx
        split_abs = section_offsets[sec_idx] + lod_split_bytes.get(sec_idx, 0)
        struct.pack_into("<I", sec0_data, off + lod_idx * 4, split_abs)
    section_payloads[0] = bytes(sec0_data)

    assembled = bytearray(header)
    for slot in range(8):
        payload = section_payloads.get(slot)
        if payload is None:
            continue
        struct.pack_into("<I", assembled, 0x10 + slot * 8, 0)
        struct.pack_into("<I", assembled, 0x10 + slot * 8 + 4, len(payload))
        assembled.extend(payload)
    return bytes(assembled)


def _build_pac_full_rebuild(
    original_mesh: ParsedMesh,
    working_mesh: ParsedMesh,
    original_data: bytes,
    *,
    clone_descriptor_sources: Sequence[int] = (),
    clone_descriptor_names: Sequence[str] = (),
    output_descriptor_sources: Sequence[int] = (),
    output_descriptor_names: Sequence[str] = (),
    preserve_runtime_abi: bool = False,
    preserve_original_submesh_indices: Sequence[int] = (),
    preserve_source_skin_record_indices: Sequence[int] = (),
    second_uv_rows: Mapping[int, Sequence[bytes | None]] | None = None,
) -> bytes:
    """Rebuild PAC geometry sections from scratch for topology-changing imports.

    Lower LODs: a part whose positions and faces are unchanged keeps the
    source's own lower-LOD records (with re-mapped skin lanes when its weights
    changed); any other rebuilt part writes its full LOD0 geometry at every
    stored LOD. Descriptors the parser could not read are carried over as they
    were, or the rebuild is refused.

    ``second_uv_rows`` gives a part's bytes 12-15 per vertex (the second UV set);
    without it, or where a row is None, they stay as the donor record has them.
    """
    sections = _parse_par_sections(original_data)
    sec_by_idx = {sec["index"]: sec for sec in sections}
    sec0 = sec_by_idx.get(0)
    if not sec0:
        raise ValueError("PAC section table is missing section 0.")

    n_lods = original_data[sec0["offset"] + 4] if sec0["size"] >= 5 else 0
    if n_lods <= 0 or n_lods > 10:
        raise ValueError(f"Invalid PAC LOD count: {n_lods}")
    if n_lods > 4:
        # The parser reads at most four geometry LODs and treats higher slots as
        # auxiliary data; rebuilding by the raw count would overwrite that data.
        raise ValueError(f"This PAC declares {n_lods} LODs; CDMW can rebuild PAC files with at most 4.")

    lod0_section_index = _pac_lod0_section_index(sections, n_lods)
    all_descriptors = _validated_pac_descriptor_prefix(
        _find_pac_descriptors(original_data, sec0["offset"], sec0["size"], n_lods),
        sections,
        lod_count=n_lods,
    )
    sec0_data = bytearray(original_data[sec0["offset"]:sec0["offset"] + sec0["size"]])
    if len(all_descriptors) < len(original_mesh.submeshes):
        raise ValueError("PAC descriptor count does not match the parsed original submesh set.")
    part_descriptors = _pac_part_descriptor_indices(original_mesh, all_descriptors)
    descriptor_part = {descriptor: part for part, descriptor in enumerate(part_descriptors)}
    part_descriptor_list = [all_descriptors[index] for index in part_descriptors]
    preserved_lods = {}
    if preserve_original_submesh_indices:
        if (clone_descriptor_sources or clone_descriptor_names or output_descriptor_sources or output_descriptor_names
                or len(working_mesh.submeshes) != len(original_mesh.submeshes)):
            raise ValueError("Original PAC LOD preservation requires the original draw-section layout.")
        preserved_lods = _preserved_pac_lod_records(
            original_data, original_mesh, working_mesh, all_descriptors, sec_by_idx, n_lods,
            preserve_original_submesh_indices, part_descriptors)
    if preserve_runtime_abi and (clone_descriptor_sources or clone_descriptor_names or output_descriptor_sources or output_descriptor_names):
        raise ValueError("PAC runtime ABI preservation cannot clone or rename draw descriptors.")
    output_descriptor_sources = tuple(int(index) for index in tuple(output_descriptor_sources or ()))
    # Each output entry is (descriptor, working part index or None, source part index).
    # ``None`` marks a source descriptor the parser could not read, carried over as
    # is; its third field is then the descriptor index.
    output_entries: list[tuple[object, int | None, int]] = []
    retained_descriptors: list[int] = []
    if output_descriptor_sources:
        if len(output_descriptor_sources) != len(working_mesh.submeshes):
            raise ValueError(
                "PAC source-owned output descriptor plan does not match the working mesh: "
                f"{len(output_descriptor_sources)} descriptor source(s), {len(working_mesh.submeshes)} submesh(es)."
            )
        descriptors = _build_pac_output_descriptors(
            sec0_data,
            sec0_offset=sec0["offset"],
            descriptors=part_descriptor_list,
            descriptor_source_indices=output_descriptor_sources,
            descriptor_names=output_descriptor_names,
        )
        output_entries = [
            (descriptors[sm_idx], sm_idx, output_descriptor_sources[sm_idx])
            for sm_idx in range(len(working_mesh.submeshes))
        ]
        clone_descriptor_sources = ()
    else:
        clone_descriptor_sources = tuple(int(index) for index in tuple(clone_descriptor_sources or ()))
        expected_submesh_count = len(original_mesh.submeshes) + len(clone_descriptor_sources)
        if len(working_mesh.submeshes) != expected_submesh_count:
            raise ValueError(
                "PAC dense replacement output plan does not match the working mesh: "
                f"{len(working_mesh.submeshes)} submesh(es), expected {expected_submesh_count}."
            )
        for clone_ordinal, source_index in enumerate(clone_descriptor_sources, start=1):
            if source_index < 0 or source_index >= len(original_mesh.submeshes):
                raise ValueError(f"PAC cloned draw section {clone_ordinal} references missing descriptor {source_index}.")
        descriptors = _append_pac_cloned_descriptors(
            sec0_data,
            sec0_offset=sec0["offset"],
            descriptors=list(all_descriptors),
            clone_descriptor_sources=[part_descriptors[index] for index in clone_descriptor_sources],
            clone_descriptor_names=clone_descriptor_names,
        )
        for descriptor_index in range(len(all_descriptors)):
            part = descriptor_part.get(descriptor_index)
            if part is None:
                retained_descriptors.append(descriptor_index)
            output_entries.append((descriptors[descriptor_index], part, part if part is not None else descriptor_index))
        for clone_ordinal, source_index in enumerate(clone_descriptor_sources):
            output_entries.append((
                descriptors[len(all_descriptors) + clone_ordinal],
                len(original_mesh.submeshes) + clone_ordinal,
                source_index,
            ))
    try:
        retained_lods = _original_pac_lod_records(
            original_data, all_descriptors, sec_by_idx, n_lods, retained_descriptors)
    except ValueError as exc:
        raise ValueError(
            "This PAC has a draw section CDMW cannot read, and rebuilding the file would lose it. "
            f"({exc})"
        ) from exc
    preserved_sections = {
        sec["index"]: original_data[sec["offset"]:sec["offset"] + sec["size"]]
        for sec in sections
        if sec["index"] > lod0_section_index
        or 0 < sec["index"] <= lod0_section_index - n_lods
    }
    prepared_submeshes = []
    for desc, sm_idx, source_target_index in output_entries:
        if sm_idx is None:
            # A descriptor without parsed geometry: its records and counts stay as they were.
            prepared_submeshes.append({"preserved_lods": retained_lods[source_target_index]})
            continue
        new_sm = working_mesh.submeshes[sm_idx]
        if source_target_index < 0 or source_target_index >= len(original_mesh.submeshes):
            raise ValueError(f"PAC cloned submesh {sm_idx} references invalid source target {source_target_index}.")
        orig_sm = original_mesh.submeshes[source_target_index]
        if sm_idx in preserved_lods:
            prepared_submeshes.append({"preserved_lods": preserved_lods[sm_idx]})
            continue
        if not new_sm.vertices and not new_sm.faces:
            rel_desc_off = desc.descriptor_offset - sec0["offset"]
            if rel_desc_off < 0 or rel_desc_off + 40 > len(sec0_data):
                raise ValueError(f"PAC descriptor {sm_idx} points outside section 0.")
            vc_off = rel_desc_off + 40
            ic_off = vc_off + desc.stored_lod_count * 2
            for lod_idx in range(desc.stored_lod_count):
                struct.pack_into("<H", sec0_data, vc_off + lod_idx * 2, 0)
                struct.pack_into("<I", sec0_data, ic_off + lod_idx * 4, 0)
            logger.info(
                "PAC submesh %d ('%s') is an empty placeholder; writing zero vertex/index counts.",
                sm_idx,
                new_sm.name,
            )
            continue

        if not orig_sm.source_vertex_offsets or orig_sm.source_vertex_stride < 12:
            raise ValueError(
                f"PAC submesh {sm_idx} is missing source vertex metadata for a full rebuild."
            )

        donor_records = []
        for rec_off in orig_sm.source_vertex_offsets:
            if rec_off < 0 or rec_off + orig_sm.source_vertex_stride > len(original_data):
                raise ValueError(
                    f"PAC vertex record for submesh {sm_idx} points outside the file."
                )
            donor_records.append(original_data[rec_off:rec_off + orig_sm.source_vertex_stride])
        donor_indices = _choose_pac_donor_indices(orig_sm, new_sm)
        preserve_skin = sm_idx in preserve_source_skin_record_indices
        if preserve_skin:
            if (not source_vertex_map_is_target_donor_lineage(orig_sm, new_sm)
                    or (bool(orig_sm.bone_indices) != bool(new_sm.bone_indices))
                    or (bool(orig_sm.bone_weights) != bool(new_sm.bone_weights))
                    or (orig_sm.bone_indices and (len(new_sm.bone_indices) != len(new_sm.vertices)
                        or len(new_sm.bone_weights) != len(new_sm.vertices)
                        or any(tuple(new_sm.bone_indices[i]) != tuple(orig_sm.bone_indices[source])
                               or tuple(new_sm.bone_weights[i]) != tuple(orig_sm.bone_weights[source])
                               for i, source in enumerate(donor_indices))))):
                raise ValueError(f"PAC part {sm_idx} cannot preserve unverified original skin records.")
        skin_export = not preserve_skin and pac_skin_export_enabled(orig_sm, new_sm, sm_idx)
        clean_shading_records = not preserve_skin and bool(
            getattr(new_sm, "clean_donor_shading_records", False)
            or getattr(working_mesh, "clean_donor_shading_records", False)
        )
        stored_lod_count = max(1, min(n_lods, orig_sm.source_lod_count or desc.stored_lod_count or n_lods))
        # The source's own lower LODs still describe a part whose positions,
        # faces, UVs and normals are unchanged (a weight-only rebuild such as
        # armour weight transfer). Keep them, with skin lanes taken from the
        # matching LOD0 vertex, instead of inventing new ones.
        source_lower_lods = None
        if (stored_lod_count > 1 and sm_idx == source_target_index and not output_descriptor_sources
                and not clean_shading_records
                and all(list(getattr(orig_sm, channel) or ()) == list(getattr(new_sm, channel) or ())
                        for channel in ("vertices", "faces", "uvs", "normals"))):
            try:
                source_lower_lods = _original_pac_lod_records(
                    original_data, all_descriptors, sec_by_idx, n_lods,
                    [part_descriptors[sm_idx]])[part_descriptors[sm_idx]]
            except ValueError:
                source_lower_lods = None
        if source_lower_lods is not None:
            # Lower-LOD records were quantised against the source bounds; keep them.
            bmin = tuple(orig_sm.source_bbox_min)
            extent = tuple(orig_sm.source_bbox_extent)
        else:
            bmin, bmax = _compute_bbox(new_sm.vertices)
            extent = tuple(bmax[i] - bmin[i] for i in range(3))
        lod_variants = _pac_lod_variants_for_submesh(new_sm, desc, stored_lod_count)
        if not lod_variants:
            lod_variants = [new_sm]
        rel_desc_off = desc.descriptor_offset - sec0["offset"]
        if rel_desc_off < 0 or rel_desc_off + 40 > len(sec0_data):
            raise ValueError(f"PAC descriptor {sm_idx} points outside section 0.")

        if source_lower_lods is None:
            _patch_pac_descriptor_bounds(sec0_data, rel_desc_off, bmin, extent)
        vc_off = rel_desc_off + 40
        ic_off = vc_off + desc.stored_lod_count * 2
        for lod_idx in range(desc.stored_lod_count):
            if lod_idx and source_lower_lods is not None:
                continue  # the source counts already describe the kept records
            variant = lod_variants[min(lod_idx, len(lod_variants) - 1)] if lod_variants else new_sm
            struct.pack_into("<H", sec0_data, vc_off + lod_idx * 2, len(variant.vertices))
            struct.pack_into("<I", sec0_data, ic_off + lod_idx * 4, len(variant.faces) * 3)

        prepared_submeshes.append({
            "sm_idx": sm_idx,
            "submesh": new_sm,
            "donor_records": donor_records,
            "donor_indices": donor_indices,
            "bbox_min": bmin,
            "bbox_extent": extent,
            "stored_lod_count": stored_lod_count,
            "clean_shading_records": clean_shading_records,
            "lod_variants": lod_variants,
            "skin_export": skin_export,
            "source_lower_lods": source_lower_lods,
        })

    def _finish_record(prepared, donor_rec: bytearray, skin_vi: int, sm_idx: int) -> bool:
        """Apply the shading, skin and cloth lane rules shared by every written record."""
        retain_cloth = (len(donor_rec) > PAC_SKIN_GATE_OFFSET
                        and donor_rec[PAC_SKIN_GATE_OFFSET] & PAC_SKIN_GATE_MASK != PAC_SKIN_GATE_DISABLED
                        and any(donor_rec[32:36])
                        and (not prepared["skin_export"] or len(prepared["submesh"].bone_indices[skin_vi]) <= 4))
        if prepared["clean_shading_records"]:
            if len(donor_rec) >= 8:
                struct.pack_into("<H", donor_rec, 6, 0)
            if len(donor_rec) >= 28 and not retain_cloth:
                # The six packed skin slots, not shading state; see the note on the
                # same lanes in _build_pac_in_place. When skin_export is on below,
                # patch_pac_vertex_skin rewrites them from the authored rows.
                donor_rec[20:28] = b"\x00" * 8
        return retain_cloth

    def _write_skin(prepared, donor_rec: bytearray, skin_vi: int, sm_idx: int, retain_cloth: bool) -> None:
        if prepared["skin_export"]:
            if not retain_cloth and (preserve_runtime_abi
                    or len(prepared["submesh"].bone_indices[skin_vi]) > 4):
                # Generated hair and partial imports also need the ordinary
                # shader branch when their skeletal weights occupy guide slots.
                # Rows with up to four bones retain their valid guide binding.
                donor_rec[PAC_SKIN_WEIGHT_OFFSET + PAC_SKIN_PALETTE_SLOTS:
                          PAC_SKIN_WEIGHT_OFFSET + PAC_SKIN_INFLUENCES] = bytes(
                    PAC_SKIN_INFLUENCES - PAC_SKIN_PALETTE_SLOTS
                )
                donor_rec[PAC_SKIN_EXTRA_INDEX_OFFSET:PAC_SKIN_EXTRA_INDEX_OFFSET + 4] = PAC_SKIN_EXTRA_INDEX_SENTINEL
                if len(donor_rec) > PAC_SKIN_GATE_OFFSET:
                    donor_rec[PAC_SKIN_GATE_OFFSET] = (
                        donor_rec[PAC_SKIN_GATE_OFFSET] & ~PAC_SKIN_GATE_MASK
                    ) | PAC_SKIN_GATE_DISABLED
            patch_pac_vertex_skin(donor_rec, prepared["submesh"], skin_vi, sm_idx)
        if retain_cloth:
            # Preserving a donor must not publish invalid guide fetches.
            pac_cloth_binding(donor_rec, 0)

    lod_payloads: dict[int, bytes] = {}
    lod_split_bytes: dict[int, int] = {}
    for sec_idx in range(lod0_section_index - n_lods + 1, lod0_section_index + 1):
        lod_idx = lod0_section_index - sec_idx
        verts_buf = bytearray()
        idx_buf = bytearray()

        for prepared in prepared_submeshes:
            if "preserved_lods" in prepared:
                vertices, indices = prepared["preserved_lods"][lod_idx]
                verts_buf.extend(vertices)
                idx_buf.extend(indices)
                continue
            if lod_idx >= prepared["stored_lod_count"]:
                continue
            sm_idx = prepared["sm_idx"]
            if lod_idx and prepared["source_lower_lods"] is not None:
                vertices, indices = prepared["source_lower_lods"][lod_idx]
                if prepared["skin_export"]:
                    sources = _pac_lower_lod_skin_sources(
                        vertices, prepared["donor_records"], prepared["bbox_min"], prepared["bbox_extent"])
                    for record_index, skin_vi in enumerate(sources):
                        donor_rec = bytearray(vertices[record_index * 40:record_index * 40 + 40])
                        retain_cloth = _finish_record(prepared, donor_rec, skin_vi, sm_idx)
                        _write_skin(prepared, donor_rec, skin_vi, sm_idx, retain_cloth)
                        verts_buf.extend(donor_rec)
                else:
                    verts_buf.extend(vertices)
                idx_buf.extend(indices)
                continue
            lod_variants = prepared["lod_variants"]
            sm = lod_variants[min(lod_idx, len(lod_variants) - 1)] if lod_variants else prepared["submesh"]
            donor_records = prepared["donor_records"]
            donor_indices = prepared["donor_indices"]
            normals = (
                sm.normals
                if len(getattr(sm, "normals", ()) or ()) == len(sm.vertices)
                else _compute_smooth_normals(sm.vertices, sm.faces)
            )
            new_uvs = sm.uvs if len(getattr(sm, "uvs", ()) or ()) == len(sm.vertices) else []
            source_vertex_map = (
                list(getattr(sm, "source_vertex_map", ()) or [])
                if len(getattr(sm, "source_vertex_map", ()) or []) == len(sm.vertices)
                else list(range(len(sm.vertices)))
            )
            bbox_min = prepared["bbox_min"]
            bbox_extent = prepared["bbox_extent"]
            clean_shading_records = prepared["clean_shading_records"]
            second_uvs = (second_uv_rows or {}).get(sm_idx, ())
            for vi, vertex in enumerate(sm.vertices):
                base_vi = source_vertex_map[vi] if vi < len(source_vertex_map) else vi
                skin_vi = int(base_vi)
                base_vi = max(0, min(base_vi, len(donor_indices) - 1))
                donor_rec = bytearray(donor_records[donor_indices[base_vi]])
                retain_cloth = _finish_record(prepared, donor_rec, skin_vi, sm_idx)
                struct.pack_into(
                    "<HHH",
                    donor_rec,
                    0,
                    _quantize_pac_u16(vertex[0], bbox_min[0], bbox_extent[0]),
                    _quantize_pac_u16(vertex[1], bbox_min[1], bbox_extent[1]),
                    _quantize_pac_u16(vertex[2], bbox_min[2], bbox_extent[2]),
                )

                if len(donor_rec) >= 12:
                    if new_uvs:
                        donor_rec[8:12] = _pack_pac_uv(new_uvs[vi], sm_idx, vi)

                if len(donor_rec) >= 20:
                    existing_normal = struct.unpack_from("<I", donor_rec, 16)[0]
                    struct.pack_into(
                        "<I",
                        donor_rec,
                        16,
                        _pack_pac_normal(
                            normals[vi],
                            0 if clean_shading_records else existing_normal,
                        ),
                    )

                _write_skin(prepared, donor_rec, skin_vi, sm_idx, retain_cloth)
                if vi < len(second_uvs) and second_uvs[vi] is not None:
                    donor_rec[12:16] = second_uvs[vi]
                verts_buf.extend(donor_rec)

            for face in sm.faces:
                a, b, c = face
                if a >= len(sm.vertices) or b >= len(sm.vertices) or c >= len(sm.vertices):
                    raise ValueError(f"PAC face in submesh {sm_idx} references an out-of-range vertex.")
                idx_buf.extend(struct.pack("<HHH", a, b, c))

        lod_split_bytes[sec_idx] = len(verts_buf)
        lod_payloads[sec_idx] = bytes(verts_buf + idx_buf)

    assembled = _assemble_pac_sections(
        original_data, sec0_data, lod_payloads, lod_split_bytes, preserved_sections, lod0_section_index, n_lods)

    _require_pac_rebuild_reads_back_lod0(assembled, working_mesh.path, lod0_section_index)
    logger.info(
        "Built PAC %s with full rebuild: %d bytes, %d submeshes, %d verts, %d faces",
        working_mesh.path,
        len(assembled),
        len(working_mesh.submeshes),
        sum(len(sm.vertices) for sm in working_mesh.submeshes),
        sum(len(sm.faces) for sm in working_mesh.submeshes),
    )
    return assembled


def _require_pac_rebuild_reads_back_lod0(rebuilt: bytes, path: str, lod0_section_index: int) -> None:
    """Refuse output that CDMW itself would read back from a lower LOD instead of LOD0."""
    section = next((item for item in _parse_par_sections(rebuilt) if item["index"] == lod0_section_index), None)
    reparsed = parse_pac(rebuilt, str(path or ""))
    if section is None or not reparsed.submeshes or not all(
        section["offset"] <= part.source_index_offset < section["offset"] + section["size"]
        for part in reparsed.submeshes
    ):
        raise ValueError(
            "The rebuilt PAC would read back from one of its lower LODs instead of LOD0, so it was not written."
        )


def _format_roundtrip_topology_error(
    *,
    mesh_label: str,
    original_mesh: ParsedMesh,
    imported_mesh: ParsedMesh,
) -> str:
    return "\n".join(
        [
            f"{mesh_label} round-trip import failed.",
            "",
            "Original mesh:",
            f"  submeshes: {len(original_mesh.submeshes)}",
            f"  vertices: {sum(len(sm.vertices) for sm in original_mesh.submeshes)}",
            f"  faces: {sum(len(sm.faces) for sm in original_mesh.submeshes)}",
            "",
            "Imported OBJ:",
            f"  submeshes: {len(imported_mesh.submeshes)}",
            f"  vertices: {sum(len(sm.vertices) for sm in imported_mesh.submeshes)}",
            f"  faces: {sum(len(sm.faces) for sm in imported_mesh.submeshes)}",
            "",
            "This mode requires the imported OBJ to keep the original mesh structure. "
            "Use Static Mesh Replacement mode to import a different model.",
        ]
    )


def build_pac(mesh: ParsedMesh, original_data: bytes) -> bytes:  # noqa: F811
    """Rebuild a PAC binary from a modified mesh."""
    if not original_data or original_data[:4] != b"PAR ":
        raise ValueError("Original PAC data required for rebuild")

    original_mesh = parse_pac(original_data, mesh.path)
    if not original_mesh.submeshes:
        raise ValueError("Original PAC could not be parsed into usable geometry")

    working_mesh = copy.deepcopy(mesh)
    working_mesh = _merge_partial_pac_import(original_mesh, working_mesh)
    _align_submesh_order_like_original(original_mesh, working_mesh)

    if len(original_mesh.submeshes) != len(working_mesh.submeshes):
        raise ValueError(
            _format_roundtrip_topology_error(
                mesh_label="PAC",
                original_mesh=original_mesh,
                imported_mesh=working_mesh,
            )
        )
    exact_skin_targets = _exact_pac_skin_weight_targets(working_mesh)
    any_skin_weights_changed = any(
        pac_skin_weights_changed(original, updated)
        for original, updated in zip(
            original_mesh.submeshes,
            working_mesh.submeshes,
        )
    )
    if exact_skin_targets and any_skin_weights_changed:
        return _build_pac_with_exact_skin_weights(
            original_mesh,
            working_mesh,
            original_data,
            exact_skin_targets,
        )

    if _pac_needs_full_rebuild(original_mesh, working_mesh):
        return _build_pac_full_rebuild(original_mesh, working_mesh, original_data)
    return _build_pac_in_place(original_mesh, working_mesh, original_data)
