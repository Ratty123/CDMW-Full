from __future__ import annotations

import copy
from collections.abc import Mapping

from cdmw.modding.mesh_deformer import copy_extra_submesh_attrs
from cdmw.modding.mesh_edit_ops import refresh_mesh_totals
from cdmw.modding.mesh_parser import ParsedMesh
from cdmw.modding.mesh_skinning import SOURCE_VERTEX_MAP_TOPOLOGY
from cdmw.services.mesh_service_native_session import (
    _allow_python_service_clone_fallback,
    _service_call,
)
from cdmw.services.mesh_service_state import _MeshEditSession, _MeshHistorySnapshot


# Immutable snapshots of the source asset: tuples of frozen, slotted
# dataclasses (``MeshLod`` down to one ``MeshVertex`` per source vertex) and
# the original bytes. Deep-copying them reconstructed tens of thousands of
# objects on every session open and every working-mesh clone, which on a
# 27k-vertex character was most of a second per clone, to produce a structure
# nothing ever mutates. They are shared by reference instead.
_SHARED_IMMUTABLE_VALIDATION_METADATA = frozenset(
    {
        "_cdmw_original_data",
        "_cdmw_mesh_asset_lods",
        "_cdmw_mesh_asset_material_slots",
        "_cdmw_mesh_asset_unknown_sections",
    }
)


def _native_clone_failure_detail(mesh: ParsedMesh, stage: str) -> str:
    if getattr(mesh, "lod_levels", None):
        return f"{stage}: native submesh snapshots do not support LOD collections"
    detail = str(_service_call("last_native_mesh_core_job_error") or "").strip()
    return f"{stage}: {detail or 'native snapshot payload was unavailable or invalid'}"


# What a draft saved about its own parts. The game's file does not know the vertices
# a draft added or removed, the colours of an imported part or the bones it uses.
_DRAFT_OWNED_PART_ATTRIBUTES = (
    "uv_sets", "vertex_colors", "morph_targets", "morph_normals", "morph_tangents", "morph_weights",
    "interchange_material", "interchange_skin", "interchange_transform", "interchange_node_index",
    "interchange_vertex_ids", "source_bone_palette", "source_skin_weight_layout",
)


def _copy_mesh_validation_metadata(source: ParsedMesh, target: ParsedMesh) -> None:
    _copy_mesh_level_validation_metadata(source, target)
    for source_submesh, target_submesh in zip(tuple(source.submeshes or ()), tuple(target.submeshes or ())):
        copy_extra_submesh_attrs(source_submesh, target_submesh)


def _copy_draft_validation_metadata(source: ParsedMesh, target: ParsedMesh) -> None:
    """Give a restored draft the opened file's metadata and leave what the draft says about its parts."""

    _copy_mesh_level_validation_metadata(source, target)
    for source_submesh, target_submesh in _draft_part_pairs(source, target):
        kept = {
            name: value for name in _DRAFT_OWNED_PART_ATTRIBUTES
            if (value := getattr(target_submesh, name, None))
        }
        provenance = getattr(target_submesh, "topology_provenance", None)
        # A topology edit can leave an imported sibling with an identity map
        # but no provenance table. Its indices still address the imported
        # mesh, not the opened PAC's original vertex records.
        if provenance is not None or target_submesh.source_vertex_map_authority == SOURCE_VERTEX_MAP_TOPOLOGY:
            kept["topology_provenance"] = provenance
            kept["source_vertex_map"] = target_submesh.source_vertex_map
            kept["source_vertex_map_authority"] = target_submesh.source_vertex_map_authority
        copy_extra_submesh_attrs(source_submesh, target_submesh)
        for name, value in kept.items():
            setattr(target_submesh, name, value)


def _draft_part_pairs(source: ParsedMesh, target: ParsedMesh) -> list[tuple[object, object]]:
    """Which part of the opened file each restored part came from.

    A part that was deleted moves the later ones up, so the file's record of the
    part decides where both have one, and the position only where they do not.
    """

    parts = tuple(source.submeshes or ())
    restored = tuple(target.submeshes or ())
    records = [int(getattr(part, "source_descriptor_offset", -1)) for part in parts]
    # A set holds the parts of several files, whose records repeat each other's places.
    in_set = any(getattr(part, "_cdmw_mesh_asset_id", "") for part in restored)
    if in_set or min(records, default=-1) < 0 or len(set(records)) != len(records):
        return list(zip(parts, restored))
    by_record = dict(zip(records, parts))
    pairs = []
    for index, part in enumerate(restored):
        original = by_record.get(int(getattr(part, "source_descriptor_offset", -1)))
        if original is None and len(restored) == len(parts):
            original = parts[index]
        if original is not None:
            pairs.append((original, part))
    return pairs


def _copy_mesh_level_validation_metadata(source: ParsedMesh, target: ParsedMesh) -> None:
    for name in (
        "_cdmw_original_data",
        "_cdmw_mesh_asset_parse_confidence",
        "_cdmw_mesh_asset_source_hash",
        "_cdmw_mesh_asset_inferred_bone_count",
        "_cdmw_no_op_roundtrip_report",
        "_cdmw_mesh_asset_lods",
        "_cdmw_mesh_asset_material_slots",
        "_cdmw_mesh_asset_unknown_sections",
        "_cdmw_sidecar_source_asset_hash",
        "_cdmw_sidecar_source_asset_size",
        "_cdmw_edit_operations",
        "_cdmw_requires_edit_operations",
        "material_slots",
        "unknown_sections",
        "interchange_palette_extension",
        "interchange_skeleton",
    ):
        if not hasattr(source, name):
            continue
        value = getattr(source, name)
        if name in _SHARED_IMMUTABLE_VALIDATION_METADATA and isinstance(value, (tuple, bytes, str, int, float, bool, type(None))):
            setattr(target, name, value)
            continue
        setattr(target, name, copy.deepcopy(value))


def _displayed_level_view(mesh: ParsedMesh) -> ParsedMesh:
    """The mesh without its LOD list when its parts are the displayed LOD0.

    PAM/PAMLOD parsers keep every level, while a session edits the displayed
    one and the exact writers take the other levels from the source bytes.
    Restored session clones never carry the list, but the native snapshot
    refuses a mesh that does, so every PAMLOD failed to open.

    Only LOD0 drops the list: edit operations, their coverage check and export
    validation number a mesh without a list as LOD0, so a lower level keeps it.
    """
    levels = getattr(mesh, "lod_levels", None)
    if not levels:
        return mesh
    try:
        index = int(getattr(mesh, "active_lod_index", getattr(mesh, "displayed_lod_index", 0)) or 0)
    except (TypeError, ValueError, OverflowError):
        return mesh
    if index != 0 or levels[0] is not mesh.submeshes:
        return mesh
    view = copy.copy(mesh)
    view.lod_levels = []
    return view


def _clone_mesh_pair_for_session_open(mesh: ParsedMesh) -> tuple[ParsedMesh, ParsedMesh]:
    mesh = _displayed_level_view(mesh)
    if not _service_session_native_clone_supported(mesh):
        return _clone_mesh_pair_for_service_python_fallback(
            mesh,
            "session.open_clone_unsupported_topology",
            "Python edit-session open clone fallback used for unsupported topology",
            guard_native_supported=False,
        )
    native_snapshot: Mapping[str, object] | None = None
    stage = "snapshot creation"
    failure = ""
    try:
        native_snapshot = _service_call("snapshot_native_mesh_submeshes", mesh)  # type: ignore[assignment]
        failure = _native_clone_failure_detail(mesh, stage) if native_snapshot is None else ""
        if native_snapshot is not None:
            stage = "snapshot restoration"
            working_mesh = ParsedMesh()
            base_mesh = ParsedMesh()
            if (
                _service_call("restore_native_mesh_submesh_snapshot", working_mesh, native_snapshot)
                and _service_call("restore_native_mesh_submesh_snapshot", base_mesh, native_snapshot)
            ):
                refresh_mesh_totals(working_mesh)
                refresh_mesh_totals(base_mesh)
                return working_mesh, base_mesh
            failure = _native_clone_failure_detail(mesh, stage)
    except Exception as exc:
        failure = f"{stage}: {type(exc).__name__}: {exc}"
    finally:
        if native_snapshot is not None:
            _service_call("dispose_native_mesh_submesh_snapshot", native_snapshot)
    try:
        return _clone_mesh_pair_for_service_python_fallback(
            mesh,
            "session.open_clone",
            "Python edit-session open clone fallback blocked while native mesh core is available",
        )
    except RuntimeError as exc:
        raise RuntimeError(f"{exc} [{failure}]") from exc


def _clone_mesh_for_service_native_snapshot(mesh: ParsedMesh, operation: str, reason: str) -> ParsedMesh:
    if not _service_session_native_clone_supported(mesh):
        return _clone_mesh_for_service_python_fallback(
            mesh,
            f"{operation}.unsupported_topology",
            reason,
            guard_native_supported=False,
        )
    native_snapshot: Mapping[str, object] | None = None
    stage = "snapshot creation"
    failure = ""
    try:
        native_snapshot = _service_call("snapshot_native_mesh_submeshes", mesh)  # type: ignore[assignment]
        failure = _native_clone_failure_detail(mesh, stage) if native_snapshot is None else ""
        if native_snapshot is not None:
            stage = "snapshot restoration"
            restored_mesh = ParsedMesh()
            if _service_call("restore_native_mesh_submesh_snapshot", restored_mesh, native_snapshot):
                refresh_mesh_totals(restored_mesh)
                stage = "snapshot metadata copy"
                _copy_mesh_validation_metadata(mesh, restored_mesh)
                return restored_mesh
            failure = _native_clone_failure_detail(mesh, stage)
    except Exception as exc:
        failure = f"{stage}: {type(exc).__name__}: {exc}"
    finally:
        if native_snapshot is not None:
            _service_call("dispose_native_mesh_submesh_snapshot", native_snapshot)
    try:
        return _clone_mesh_for_service_python_fallback(mesh, operation, reason)
    except RuntimeError as exc:
        raise RuntimeError(f"{exc} [{failure}]") from exc


def _clone_history_snapshot_for_python_fallback(session: _MeshEditSession) -> _MeshHistorySnapshot:
    return _MeshHistorySnapshot(
        mesh=_service_call("clone_mesh_for_editing", session.working_mesh),  # type: ignore[arg-type]
        mode=session.mode,
        selection=session.selection,
        edit_operations=tuple(session.edit_operations),
        material_generation=session.material_generation,
        committed_texture_resources=tuple(
            session.committed_texture_resources[key]
            for key in sorted(session.committed_texture_resources)
        ),
        object_transform=session.object_transform,
    )


def _clone_mesh_pair_for_service_python_fallback(
    mesh: ParsedMesh,
    operation: str,
    reason: str,
    *,
    guard_native_supported: bool = True,
) -> tuple[ParsedMesh, ParsedMesh]:
    if guard_native_supported and not _allow_python_service_clone_fallback(mesh, operation, reason):
        raise RuntimeError("native edit-session clone failed and Python fallback was blocked")
    return (
        _service_call("clone_mesh_for_editing", mesh),  # type: ignore[return-value]
        _service_call("clone_mesh_for_editing", mesh),  # type: ignore[return-value]
    )


def _clone_mesh_for_service_python_fallback(
    mesh: ParsedMesh,
    operation: str,
    reason: str,
    *,
    guard_native_supported: bool = True,
) -> ParsedMesh:
    if guard_native_supported and not _allow_python_service_clone_fallback(mesh, operation, reason):
        raise RuntimeError("native mesh clone failed and Python fallback was blocked")
    cloned = _service_call("clone_mesh_for_editing", mesh)
    _copy_mesh_validation_metadata(mesh, cloned)
    return cloned  # type: ignore[return-value]


def _service_session_native_clone_supported(mesh: ParsedMesh) -> bool:
    for submesh in mesh.submeshes or ():
        vertex_count = len(submesh.vertices or ())
        for raw_face in submesh.faces or ():
            if len(raw_face) != 3:
                return False
            for raw_index in raw_face:
                try:
                    vertex_index = int(raw_index)
                except (TypeError, ValueError, OverflowError):
                    return False
                if vertex_index < 0 or vertex_index >= vertex_count:
                    return False
    return True


__all__ = [
    "_clone_history_snapshot_for_python_fallback",
    "_clone_mesh_for_service_native_snapshot",
    "_clone_mesh_for_service_python_fallback",
    "_clone_mesh_pair_for_service_python_fallback",
    "_clone_mesh_pair_for_session_open",
    "_copy_mesh_validation_metadata",
    "_service_session_native_clone_supported",
]
