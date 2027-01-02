"""Pure Mesh Editor v2 edit operation contracts."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from .topology import (
    TOPOLOGY_METADATA_CONTRACT,
    TOPOLOGY_METADATA_INPUT_VERTEX_COUNT,
    TOPOLOGY_METADATA_KEYS,
    TOPOLOGY_METADATA_OUTPUT_VERTEX_COUNT,
    TOPOLOGY_PROVENANCE_VERSION,
    TOPOLOGY_REBUILDABLE_OPERATIONS,
    validate_topology_provenance,
)


#: Topology-changing operations the exact PAC LOD0 rebuild can serialize. They are
#: safe only because every output vertex and triangle carries validated
#: original-relative provenance; see :mod:`cdmw.domain.mesh.topology`.
TOPOLOGY_MESH_EDIT_OPERATIONS = frozenset(TOPOLOGY_REBUILDABLE_OPERATIONS)
SAFE_MESH_EDIT_OPERATIONS = frozenset(
    {
        "replace_positions_same_count",
        "replace_normals_same_count",
        "replace_tangents_same_count",
        "replace_uv0_same_count",
        "replace_skin_weights_same_count",
        "scale_vertices",
        "translate_vertices",
        "rotate_vertices",
        "recompute_bounds",
        "preview_submesh_visibility",
    }
) | TOPOLOGY_MESH_EDIT_OPERATIONS
BLOCKED_MESH_EDIT_OPERATIONS = frozenset(
    {
        "vertex_count_change",
        "index_count_change",
        "submesh_count_change",
        "lod_count_change",
        "material_reassignment",
        "bone_remapping",
        "skeleton_change",
        "automatic_lod_regeneration",
        "topology_replacement",
    }
)
_SAME_COUNT_OPERATIONS = frozenset(
    {
        "replace_positions_same_count",
        "replace_normals_same_count",
        "replace_tangents_same_count",
        "replace_uv0_same_count",
        "replace_skin_weights_same_count",
    }
)
_SOURCE_MAPPED_OPERATIONS = _SAME_COUNT_OPERATIONS | frozenset(
    {
        "scale_vertices",
        "translate_vertices",
        "rotate_vertices",
    }
)
_OPERATION_CHANGED_CHANNELS = {
    "replace_positions_same_count": "positions",
    "scale_vertices": "positions",
    "translate_vertices": "positions",
    "rotate_vertices": "positions",
    "replace_normals_same_count": "normals",
    "replace_tangents_same_count": "tangents",
    "replace_uv0_same_count": "uv0",
    # Skinning is one atomic authoring channel.  The exact PAC writer must never
    # accept an index-row edit without the matching weight row (or vice versa).
    "replace_skin_weights_same_count": "skin_weights",
    "recompute_bounds": "bounds",
    "preview_submesh_visibility": "visibility",
}
# A topology operation owns every geometry channel of its target submesh: it can
# add, remove, and renumber vertices and triangles at once.
_TOPOLOGY_CHANGED_CHANNELS = (
    "positions",
    "normals",
    "tangents",
    "uv0",
    "indices",
    "bone_indices",
    "bone_weights",
    "vertex_count",
    "index_count",
    "topology",
)
# Tangents follow from these, so an edit to one of them drops the old tangents and
# whatever reads the mesh next works them out again. Different tangents still need
# an operation of their own.
_TANGENT_SOURCE_CHANNELS = frozenset({"positions", "normals", "uv0"})


@dataclass(frozen=True, slots=True)
class MeshEditOperation:
    operation: str
    lod_index: int = 0
    submesh_index: int = -1
    vertex_count: int = 0
    source: str = ""
    created_by: str = "Mesh Editor v2"
    metadata: Mapping[str, object] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, payload: Mapping[str, object]) -> "MeshEditOperation":
        return cls(
            operation=str(payload.get("operation", "") or "").strip(),
            lod_index=_coerce_index(payload.get("lod_index"), default=0),
            submesh_index=_coerce_index(payload.get("submesh_index"), default=-1),
            vertex_count=_coerce_index(payload.get("vertex_count"), default=0),
            source=str(payload.get("source", "") or "").strip(),
            created_by=str(payload.get("created_by", "") or "Mesh Editor v2").strip() or "Mesh Editor v2",
            metadata=dict(payload.get("metadata") or {}) if isinstance(payload.get("metadata"), Mapping) else {},
        )

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "operation": self.operation,
            "lod_index": self.lod_index,
            "submesh_index": self.submesh_index,
            "vertex_count": self.vertex_count,
            "source": self.source,
            "created_by": self.created_by,
        }
        if self.metadata:
            payload["metadata"] = dict(self.metadata)
        return payload


@dataclass(frozen=True, slots=True)
class MeshEditOperationIssue:
    severity: str
    code: str
    message: str
    operation_index: int = -1
    submesh_index: int = -1


def mesh_edit_operations_from_dicts(values: Iterable[object]) -> tuple[MeshEditOperation, ...]:
    result: list[MeshEditOperation] = []
    for value in values or ():
        if isinstance(value, MeshEditOperation):
            result.append(value)
        elif isinstance(value, Mapping):
            result.append(MeshEditOperation.from_dict(value))
    return tuple(result)


def mesh_edit_operations_to_dicts(values: Iterable[MeshEditOperation]) -> tuple[dict[str, object], ...]:
    return tuple(operation.to_dict() for operation in values)


def validate_mesh_edit_operations(
    operations: Iterable[object],
    *,
    mesh: object | None = None,
    allowed_operations: Iterable[object] | None = None,
    allowed_lod_indices: Iterable[int] | None = None,
    require_source_mapping: bool = True,
) -> tuple[MeshEditOperationIssue, ...]:
    normalized = mesh_edit_operations_from_dicts(operations)
    allowed = _operation_set(allowed_operations) if allowed_operations is not None else None
    allowed_lods = _lod_index_set(allowed_lod_indices)
    issues: list[MeshEditOperationIssue] = []
    latest_topology = {
        (operation.lod_index, operation.submesh_index): index
        for index, operation in enumerate(normalized)
        if _operation_name(operation.operation) in TOPOLOGY_MESH_EDIT_OPERATIONS
    }
    historical_vertex_counts: dict[int, int] = {}
    next_topology_inputs: dict[tuple[int, int], int] = {}
    for operation_index in range(len(normalized) - 1, -1, -1):
        operation = normalized[operation_index]
        name = _operation_name(operation.operation)
        target = (operation.lod_index, operation.submesh_index)
        if name in TOPOLOGY_MESH_EDIT_OPERATIONS:
            metadata = operation.metadata if isinstance(operation.metadata, Mapping) else {}
            next_topology_inputs[target] = _coerce_index(
                metadata.get(TOPOLOGY_METADATA_INPUT_VERTEX_COUNT), default=-1,
            )
        elif name in _SOURCE_MAPPED_OPERATIONS and target in next_topology_inputs:
            # A later topology edit may remove or add vertices. Earlier
            # same-count edits describe its input, not today's compacted mesh.
            historical_vertex_counts[operation_index] = next_topology_inputs[target]
    received_counts: dict[tuple[int, int], int] = {}
    for operation_index, operation in enumerate(normalized):
        target = (operation.lod_index, operation.submesh_index)
        if _operation_name(operation.operation) in TOPOLOGY_MESH_EDIT_OPERATIONS:
            received_counts[target] = operation.vertex_count
        elif operation_index in historical_vertex_counts and target in received_counts:
            # Between two topology edits the first one's output counts. Drafts up to
            # 0.12.0-alpha.16 name the opened mesh's count as every later edit's input.
            historical_vertex_counts[operation_index] = received_counts[target]
    for operation_index, operation in enumerate(normalized):
        name = _operation_name(operation.operation)
        if not name:
            _add(issues, "blocker", "missing_edit_operation", "Edit operation is missing.", operation_index, operation.submesh_index)
            continue
        if name in BLOCKED_MESH_EDIT_OPERATIONS:
            _add(
                issues,
                "blocker",
                "blocked_edit_operation",
                f"Edit operation is blocked by default: {name}.",
                operation_index,
                operation.submesh_index,
            )
        elif name not in SAFE_MESH_EDIT_OPERATIONS:
            _add(
                issues,
                "blocker",
                "unsupported_edit_operation",
                f"Edit operation is not supported for safe rebuild: {name}.",
                operation_index,
                operation.submesh_index,
            )
        if allowed is not None and name not in allowed:
            _add(
                issues,
                "blocker",
                "disallowed_edit_operation",
                f"Edit operation is not allowed by sidecar rules: {name}.",
                operation_index,
                operation.submesh_index,
            )
        if mesh is not None:
            _validate_operation_target(
                issues,
                operation,
                operation_index,
                name,
                _submeshes_for_lod(mesh, operation.lod_index),
                allowed_lods=allowed_lods,
                require_source_mapping=require_source_mapping,
                current_topology_output=(latest_topology.get(
                    (operation.lod_index, operation.submesh_index), operation_index) == operation_index),
                historical_vertex_count=historical_vertex_counts.get(operation_index),
            )
    return tuple(issues)


def validate_mesh_edit_operation_coverage(
    operations: Iterable[object],
    *,
    mesh: object | None,
    original_mesh: object | None,
) -> tuple[MeshEditOperationIssue, ...]:
    normalized = mesh_edit_operations_from_dicts(operations)
    if not normalized or mesh is None or original_mesh is None:
        return ()
    allowed_by_target: dict[tuple[int, int], set[str]] = {}
    for operation in normalized:
        if _operation_name(operation.operation) in TOPOLOGY_MESH_EDIT_OPERATIONS:
            allowed_by_target.setdefault((operation.lod_index, operation.submesh_index), set()).update(
                _TOPOLOGY_CHANGED_CHANNELS
            )
            continue
        channel = mesh_edit_operation_changed_channel(operation.operation)
        if not channel:
            continue
        allowed = allowed_by_target.setdefault((operation.lod_index, operation.submesh_index), set())
        if channel == "skin_weights":
            allowed.update(("bone_indices", "bone_weights"))
        else:
            allowed.add(channel)

    issues: list[MeshEditOperationIssue] = []
    original_lods = _submeshes_by_lod(original_mesh)
    edited_lods = _submeshes_by_lod(mesh)
    for lod_index in range(max(len(original_lods), len(edited_lods))):
        before_submeshes = original_lods[lod_index] if lod_index < len(original_lods) else ()
        after_submeshes = edited_lods[lod_index] if lod_index < len(edited_lods) else ()
        if len(before_submeshes) != len(after_submeshes):
            _add(
                issues,
                "blocker",
                "untracked_edit_channel",
                "Mesh submesh count changed without a matching safe edit operation.",
                -1,
                -1,
            )
        for submesh_index in range(max(len(before_submeshes), len(after_submeshes))):
            before = before_submeshes[submesh_index] if submesh_index < len(before_submeshes) else None
            after = after_submeshes[submesh_index] if submesh_index < len(after_submeshes) else None
            allowed = allowed_by_target.get((lod_index, submesh_index), set())
            for channel in _changed_submesh_channels(before, after):
                if channel in allowed:
                    continue
                if (channel == "tangents" and allowed & _TANGENT_SOURCE_CHANNELS
                        and not (getattr(after, "tangents", ()) or ())):
                    continue
                _add(
                    issues,
                    "blocker",
                    "untracked_edit_channel",
                    f"Mesh channel changed without a matching safe edit operation: {channel}.",
                    -1,
                    submesh_index,
                )
    return tuple(issues)


def mesh_edit_operation_changed_channel(operation: object) -> str:
    return _OPERATION_CHANGED_CHANNELS.get(_operation_name(operation), "")


def _validate_operation_target(
    issues: list[MeshEditOperationIssue],
    operation: MeshEditOperation,
    operation_index: int,
    name: str,
    submeshes: Sequence[object],
    *,
    allowed_lods: frozenset[int],
    require_source_mapping: bool,
    current_topology_output: bool,
    historical_vertex_count: int | None,
) -> None:
    if operation.lod_index not in allowed_lods:
        _add(
            issues,
            "blocker",
            "unsupported_operation_lod",
            "Only LOD 0 edit operations are supported by the current rebuild path.",
            operation_index,
            operation.submesh_index,
        )
    if operation.submesh_index < 0 or operation.submesh_index >= len(submeshes):
        _add(
            issues,
            "blocker",
            "invalid_operation_submesh",
            "Edit operation targets a missing submesh.",
            operation_index,
            operation.submesh_index,
        )
        return
    if name in TOPOLOGY_MESH_EDIT_OPERATIONS:
        _validate_topology_operation_target(
            issues,
            operation,
            operation_index,
            submeshes,
            require_source_mapping=require_source_mapping,
            current_topology_output=current_topology_output,
        )
        return
    if name in _SOURCE_MAPPED_OPERATIONS:
        submesh = submeshes[operation.submesh_index]
        actual = len(tuple(getattr(submesh, "vertices", ()) or ()))
        expected_count = actual if historical_vertex_count is None else historical_vertex_count
        if operation.vertex_count != expected_count:
            target_description = (
                f"submesh has {actual}"
                if historical_vertex_count is None
                else f"next topology operation received {historical_vertex_count}"
            )
            _add(
                issues,
                "blocker",
                "operation_vertex_count_mismatch",
                f"Edit operation expected {operation.vertex_count} vertices but {target_description}.",
                operation_index,
                operation.submesh_index,
            )
        if not require_source_mapping:
            return
        source_map = tuple(getattr(submesh, "source_vertex_map", ()) or ())
        if len(source_map) != actual:
            _add(
                issues,
                "blocker",
                "operation_source_map_missing",
                "Safe edit operation requires a source vertex map for every edited vertex.",
                operation_index,
                operation.submesh_index,
            )
        elif any(_coerce_index(value, default=-1) < 0 for value in source_map):
            _add(
                issues,
                "blocker",
                "operation_source_map_invalid",
                "Same-count edit operation source vertex map contains invalid entries.",
                operation_index,
                operation.submesh_index,
            )


def _validate_topology_operation_target(
    issues: list[MeshEditOperationIssue],
    operation: MeshEditOperation,
    operation_index: int,
    submeshes: Sequence[object],
    *,
    require_source_mapping: bool,
    current_topology_output: bool,
) -> None:
    """A topology operation states the output it produced, not a same-count map."""
    submesh = submeshes[operation.submesh_index]
    actual = len(tuple(getattr(submesh, "vertices", ()) or ()))
    metadata = operation.metadata if isinstance(operation.metadata, Mapping) else {}
    missing = [key for key in TOPOLOGY_METADATA_KEYS if key not in metadata]
    if missing:
        _add(
            issues,
            "blocker",
            "topology_operation_metadata_missing",
            f"Topology edit operation is missing metadata: {', '.join(missing)}.",
            operation_index,
            operation.submesh_index,
        )
        return
    if str(metadata.get(TOPOLOGY_METADATA_CONTRACT) or "") != TOPOLOGY_PROVENANCE_VERSION:
        _add(
            issues,
            "blocker",
            "topology_operation_contract_unsupported",
            "Topology edit operation names an unsupported provenance contract.",
            operation_index,
            operation.submesh_index,
        )
        return
    output_vertex_count = _coerce_index(metadata.get(TOPOLOGY_METADATA_OUTPUT_VERTEX_COUNT), default=-1)
    # Earlier operations describe intermediate geometry. Only the final
    # topology operation for this target describes the current vertex count.
    # Each earlier operation must still agree with its own recorded output.
    if operation.vertex_count != output_vertex_count or (current_topology_output and output_vertex_count != actual):
        _add(
            issues,
            "blocker",
            "operation_vertex_count_mismatch",
            f"Topology edit operation expected {operation.vertex_count} vertices but submesh has {actual}.",
            operation_index,
            operation.submesh_index,
        )
    if not require_source_mapping:
        return
    # A topology name is safe only while the submesh still carries the contract
    # that makes it describable. Without one the -1 entries below would be
    # unexplained rather than authorized.
    if validate_topology_provenance(
        getattr(submesh, "topology_provenance", None),
        output_vertex_count=actual,
        output_face_count=len(tuple(getattr(submesh, "faces", ()) or ())),
    ):
        _add(
            issues,
            "blocker",
            "topology_operation_provenance_missing",
            "Topology edit operation requires validated topology provenance on its submesh.",
            operation_index,
            operation.submesh_index,
        )
        return
    source_map = tuple(getattr(submesh, "source_vertex_map", ()) or ())
    if len(source_map) != actual:
        _add(
            issues,
            "blocker",
            "operation_source_map_missing",
            "Topology edit operation requires one source vertex map entry per output vertex.",
            operation_index,
            operation.submesh_index,
        )
    elif any(_coerce_index(value, default=-2) < -1 for value in source_map):
        # -1 is the derived-vertex sentinel a validated contract authorizes; any
        # other negative value is a malformed map.
        _add(
            issues,
            "blocker",
            "operation_source_map_invalid",
            "Topology edit operation source vertex map contains invalid entries.",
            operation_index,
            operation.submesh_index,
        )


def _operation_set(values: Iterable[object] | None) -> frozenset[str]:
    return frozenset(name for name in (_operation_name(value) for value in values or ()) if name)


def _lod_index_set(values: Iterable[int] | None) -> frozenset[int]:
    if values is None:
        return frozenset({0})
    result: set[int] = set()
    for value in values:
        try:
            index = int(value)
        except (TypeError, ValueError, OverflowError):
            continue
        if index >= 0:
            result.add(index)
    return frozenset(result)


def _operation_name(value: object) -> str:
    return str(value or "").strip().casefold()


def _submeshes_by_lod(mesh: object) -> tuple[tuple[object, ...], ...]:
    lod_levels = tuple(getattr(mesh, "lod_levels", ()) or ())
    if lod_levels:
        return tuple(tuple(level or ()) for level in lod_levels)
    return (tuple(getattr(mesh, "submeshes", ()) or ()),)


def _submeshes_for_lod(mesh: object, lod_index: int) -> tuple[object, ...]:
    try:
        active_lod_index = int(
            getattr(
                mesh,
                "active_lod_index",
                getattr(mesh, "displayed_lod_index", 0),
            )
            or 0
        )
    except (TypeError, ValueError, OverflowError):
        active_lod_index = 0
    if lod_index == active_lod_index:
        active_submeshes = tuple(getattr(mesh, "submeshes", ()) or ())
        if active_submeshes:
            return active_submeshes
    lods = _submeshes_by_lod(mesh)
    if not 0 <= lod_index < len(lods):
        return ()
    return lods[lod_index]


def _changed_submesh_channels(before: object | None, after: object | None) -> tuple[str, ...]:
    if before is None or after is None:
        return ("topology",)
    fields = (
        ("vertices", "positions"),
        ("normals", "normals"),
        ("tangents", "tangents"),
        ("uvs", "uv0"),
        ("faces", "indices"),
        ("bone_indices", "bone_indices"),
        ("bone_weights", "bone_weights"),
    )
    changed = [
        channel
        for attr, channel in fields
        if tuple(getattr(before, attr, ()) or ()) != tuple(getattr(after, attr, ()) or ())
    ]
    if str(getattr(before, "material", "") or "") != str(getattr(after, "material", "") or ""):
        changed.append("material")
    if str(getattr(before, "texture", "") or "") != str(getattr(after, "texture", "") or ""):
        changed.append("texture")
    if int(getattr(before, "vertex_count", 0) or 0) != int(getattr(after, "vertex_count", 0) or 0):
        changed.append("vertex_count")
    if int(getattr(before, "face_count", 0) or 0) != int(getattr(after, "face_count", 0) or 0):
        changed.append("index_count")
    return tuple(changed)


def _coerce_index(value: object, *, default: int) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            return default
        return int(value)
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return default


def _add(
    issues: list[MeshEditOperationIssue],
    severity: str,
    code: str,
    message: str,
    operation_index: int,
    submesh_index: int,
) -> None:
    issues.append(
        MeshEditOperationIssue(
            severity=severity,
            code=code,
            message=message,
            operation_index=operation_index,
            submesh_index=submesh_index,
        )
    )


__all__ = [
    "BLOCKED_MESH_EDIT_OPERATIONS",
    "SAFE_MESH_EDIT_OPERATIONS",
    "TOPOLOGY_MESH_EDIT_OPERATIONS",
    "MeshEditOperation",
    "MeshEditOperationIssue",
    "mesh_edit_operation_changed_channel",
    "mesh_edit_operations_from_dicts",
    "mesh_edit_operations_to_dicts",
    "validate_mesh_edit_operation_coverage",
    "validate_mesh_edit_operations",
]
