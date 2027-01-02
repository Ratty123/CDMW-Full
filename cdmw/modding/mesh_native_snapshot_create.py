from __future__ import annotations

from array import array
import ctypes
import dataclasses
from importlib import import_module
import json
import math
import os
import queue
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence
from uuid import uuid4

from cdmw.modding.mesh_deformer import MeshFaceDeleteResult, MeshPartSplitResult
from cdmw.modding.mesh_native_core_constants import (
    Face,
    NATIVE_MESH_CORE_BACKEND_ID,
    NATIVE_MESH_CORE_BINARY_NAME,
    NATIVE_MESH_HISTORY_VERTEX_DELTA_ATTR,
    Vec2,
    Vec3,
    _NATIVE_MATERIAL_REPORT_ATTRS,
    _NATIVE_MESH_EDITOR_NORMAL_OPERATIONS,
    _NATIVE_MESH_SESSION_TOKEN_ATTR,
    _NATIVE_PREVIEW_MATERIAL_OVERRIDE_KEYS,
    _TRANSIENT_NATIVE_SUBMESH_ATTRS,
)
from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
from cdmw.domain.mesh.topology import SubmeshTopologyProvenance, validate_topology_provenance
from cdmw.core.helper_progress import (
    HELPER_INACTIVITY_TIMEOUT_SECONDS,
    HELPER_MAX_TOTAL_TIMEOUT_SECONDS,
    HelperProgressEvent,
    emit_helper_progress,
)
from cdmw.modding.mesh_native_dispatch import _note_native_job_failure
from cdmw.modding.mesh_native_binary_io import _write_int_binary_payload, _write_f64_binary_payload
from cdmw.models import RunCancelled


#: Minimum budget for full-mesh native snapshots. A 5 s budget timed out on
#: multi-submesh replacements and slower or AV-scanned drives, rejecting Apply
#: Replacement because Python fallback is intentionally blocked. A stop_event
#: still cancels immediately.
NATIVE_SNAPSHOT_TIMEOUT_FLOOR_SECONDS = 60.0
NATIVE_SNAPSHOT_TIMEOUT_MAX_SECONDS = 300.0


def native_submesh_snapshot_timeout_seconds(
    timeout_seconds: float | None = None,
    *,
    submesh_count: int = 0,
    total_vertices: int = 0,
    total_faces: int = 0,
) -> float:
    if timeout_seconds is not None:
        return max(0.5, float(timeout_seconds))
    scaled = (
        NATIVE_SNAPSHOT_TIMEOUT_FLOOR_SECONDS
        + max(0, int(submesh_count)) * 4.0
        + (max(0, int(total_vertices)) + max(0, int(total_faces))) / 50_000.0 * 5.0
    )
    return min(NATIVE_SNAPSHOT_TIMEOUT_MAX_SECONDS, max(NATIVE_SNAPSHOT_TIMEOUT_FLOOR_SECONDS, scaled))


def _proxy(name: str):
    def call(*args, **kwargs):
        return getattr(import_module("cdmw.modding.mesh_native_core"), name)(*args, **kwargs)

    return call

_changed_vertices_from_report_item = _proxy("_changed_vertices_from_report_item")
_ensure_native_mesh_session_submesh = _proxy("_ensure_native_mesh_session_submesh")
_face_count_json = _proxy("_face_count_json")
_index = _proxy("_index")
_iter_valid_submesh_indices = _proxy("_iter_valid_submesh_indices")
_mesh_snapshot_metadata = _proxy("_mesh_snapshot_metadata")
_native_history_delta_vertex_payload = _proxy("_native_history_delta_vertex_payload")
_native_history_vertex_delta = _proxy("_native_history_vertex_delta")
_native_job_kwargs = _proxy("_native_job_kwargs")
_native_preview_delta_output_path = _proxy("_native_preview_delta_output_path")
_native_submesh_snapshot_handle = _proxy("_native_submesh_snapshot_handle")
_native_submesh_snapshot_item = _proxy("_native_submesh_snapshot_item")
_new_native_sparse_vertex_snapshot_id = _proxy("_new_native_sparse_vertex_snapshot_id")
_put_vertex_indices_payload = _proxy("_put_vertex_indices_payload")
_run_native_mesh_core_job = _proxy("_run_native_mesh_core_job")
_run_native_mesh_core_service_job = _proxy("_run_native_mesh_core_service_job")
_submesh_snapshot_metadata = _proxy("_submesh_snapshot_metadata")
_vertex_indices_from_history_descriptor = _proxy("_vertex_indices_from_history_descriptor")
find_native_mesh_core_binary = _proxy("find_native_mesh_core_binary")


def snapshot_native_mesh_sparse_vertex_positions(
    mesh: ParsedMesh,
    vertex_indices_by_submesh: Mapping[object, object],
    *,
    stop_event: threading.Event | None = None,
    timeout_seconds: float | None = None,
) -> dict[int, dict[str, object]] | None:
    if os.environ.get("CDMW_DISABLE_NATIVE_MESH_CORE", "").strip():
        return None
    if not isinstance(vertex_indices_by_submesh, Mapping) or not vertex_indices_by_submesh:
        return None
    binary = find_native_mesh_core_binary()
    if binary is None:
        return None
    total_vertices = sum(len(getattr(submesh, "vertices", ()) or ()) for submesh in (getattr(mesh, "submeshes", ()) or ()))
    effective_timeout = native_submesh_snapshot_timeout_seconds(
        timeout_seconds,
        submesh_count=len(vertex_indices_by_submesh),
        total_vertices=total_vertices,
    )
    sidecar_root = Path(tempfile.mkdtemp(prefix="cdmw_mesh_core_sparse_snapshot_"))
    try:
        submeshes: list[dict[str, object]] = []
        vertex_counts: dict[int, int] = {}
        snapshot_id = _new_native_sparse_vertex_snapshot_id("snapshot")
        for raw_submesh_index, raw_positions_by_vertex in sorted(
            vertex_indices_by_submesh.items(),
            key=lambda item: str(item[0]),
        ):
            submesh_index = _index(raw_submesh_index)
            if submesh_index is None or not 0 <= submesh_index < len(mesh.submeshes):
                continue
            if not isinstance(raw_positions_by_vertex, Mapping):
                continue
            submesh = mesh.submeshes[submesh_index]
            vertex_count = len(getattr(submesh, "vertices", ()) or ())
            if vertex_count <= 0:
                continue
            indices: list[int] = []
            seen_indices: set[int] = set()
            raw_groups = raw_positions_by_vertex.get("groups")
            if isinstance(raw_groups, (tuple, list)) and raw_groups:
                raw_index_groups = (
                    _vertex_indices_from_history_descriptor(group, vertex_count)
                    for group in raw_groups
                    if isinstance(group, Mapping)
                )
            else:
                raw_index_groups = (raw_positions_by_vertex.keys(),)
            for raw_group_indices in raw_index_groups:
                if raw_group_indices is None:
                    continue
                for raw_vertex_index in raw_group_indices:
                    vertex_index = _index(raw_vertex_index)
                    if vertex_index is None or vertex_index < 0 or vertex_index >= vertex_count or vertex_index in seen_indices:
                        continue
                    indices.append(vertex_index)
                    seen_indices.add(vertex_index)
            if not indices:
                continue
            session_id = _ensure_native_mesh_session_submesh(
                binary,
                mesh,
                submesh_index,
                stop_event=stop_event,
                timeout_seconds=effective_timeout,
            )
            if not session_id:
                return None
            prefix = sidecar_root / f"snapshot_{submesh_index}_{len(submeshes)}"
            item: dict[str, object] = {
                "index": submesh_index,
                "session_id": session_id,
                "vertex_count": vertex_count,
                "changed_vertices_output_path": _native_preview_delta_output_path("_snapshot_vertices.bin"),
                "before_positions_output_path": _native_preview_delta_output_path("_snapshot_positions.bin"),
            }
            _put_vertex_indices_payload(item, prefix, indices, max_count=vertex_count)
            submeshes.append(item)
            vertex_counts[submesh_index] = vertex_count
        if not submeshes:
            return {}
        report = _run_native_mesh_core_job(
            binary,
            "snapshot-vertices-json",
            {
                "version": 1,
                "backend": NATIVE_MESH_CORE_BACKEND_ID,
                "operation": "snapshot_vertices",
                "sparse_snapshot_id": snapshot_id,
                "submeshes": submeshes,
            },
            **_native_job_kwargs(stop_event=stop_event, timeout_seconds=effective_timeout),
        )
        if report is None:
            return None
        result: dict[int, dict[str, object]] = {}
        for item in tuple(report.get("submeshes") or ()) if isinstance(report, Mapping) else ():
            if not isinstance(item, Mapping):
                continue
            submesh_index = _index(item.get("index"))
            if submesh_index is None or submesh_index not in vertex_counts:
                continue
            changed_vertices = _changed_vertices_from_report_item(item, vertex_counts[submesh_index])
            if changed_vertices is None:
                return None
            delta = _native_history_vertex_delta(item, submesh_index, changed_vertices)
            if delta is None:
                return None
            result[submesh_index] = {
                "groups": [
                    {
                        **_native_history_delta_vertex_payload(delta),
                        "native_sparse_snapshot_id": delta.get("native_sparse_snapshot_id", snapshot_id),
                        "before_positions_binary": delta["before_positions_binary"],
                    }
                ]
            }
        return result
    except (OSError, OverflowError, RuntimeError, ValueError):
        return None
    finally:
        shutil.rmtree(sidecar_root, ignore_errors=True)

def snapshot_native_mesh_submeshes(
    mesh: ParsedMesh,
    submesh_indices: Sequence[int] | None = None,
    *,
    stop_event: threading.Event | None = None,
    timeout_seconds: float | None = None,
    inactivity_timeout_seconds: float | None = None,
    max_total_timeout_seconds: float | None = None,
) -> dict[str, object] | None:
    if os.environ.get("CDMW_DISABLE_NATIVE_MESH_CORE", "").strip():
        return None
    if getattr(mesh, "lod_levels", None):
        return None
    binary = find_native_mesh_core_binary()
    if binary is None:
        return None
    requested = tuple(_iter_valid_submesh_indices(mesh, submesh_indices, all_when_none=True))
    if len(requested) != len(set(requested)):
        return None
    use_inactivity_watchdog = (timeout_seconds is None) or (inactivity_timeout_seconds is not None)
    total_vertices = sum(len(getattr(mesh.submeshes[i], "vertices", ()) or ()) for i in requested)
    total_faces = sum(len(getattr(mesh.submeshes[i], "faces", ()) or ()) for i in requested)
    effective_timeout = native_submesh_snapshot_timeout_seconds(
        timeout_seconds,
        submesh_count=len(requested),
        total_vertices=total_vertices,
        total_faces=total_faces,
    )
    inactivity_kwargs = (
        {
            "inactivity_timeout_seconds": float(
                inactivity_timeout_seconds
                if inactivity_timeout_seconds is not None
                else HELPER_INACTIVITY_TIMEOUT_SECONDS
            ),
            "max_total_timeout_seconds": float(
                max_total_timeout_seconds
                if max_total_timeout_seconds is not None
                else HELPER_MAX_TOTAL_TIMEOUT_SECONDS
            ),
        }
        if use_inactivity_watchdog
        else {}
    )
    snapshot_items: dict[int, dict[str, object]] = {}
    job_submeshes: list[dict[str, object]] = []
    snapshot_id = f"py-submesh-snapshot-{uuid4().hex}"
    try:
        for req_idx, submesh_index in enumerate(requested):
            submesh = mesh.submeshes[submesh_index]
            metadata = _submesh_snapshot_metadata(submesh)
            vertex_count = len(getattr(submesh, "vertices", ()) or ())
            face_count = _face_count_json(getattr(submesh, "faces", ()) or (), vertex_count)
            if vertex_count <= 0:
                snapshot_items[submesh_index] = {
                    "index": submesh_index,
                    "metadata": metadata,
                    "vertex_count": 0,
                    "face_count": 0,
                }
                provenance = getattr(submesh, "topology_provenance", None)
                if isinstance(provenance, SubmeshTopologyProvenance) and not validate_topology_provenance(
                    provenance, output_vertex_count=0, output_face_count=face_count,
                ):
                    # Empty slots have no native snapshot handle. Keep their
                    # zero-parent CSR payload alongside the Python history slot
                    # so an authoritative Redo can reopen it without losing its
                    # original-relative deletion anchor.
                    snapshot_items[submesh_index].update(
                        topology_contract=provenance.version, topology_rebuild_valid=True,
                        topology_original_vertex_count=provenance.original_vertex_count,
                        topology_original_face_count=provenance.original_face_count,
                        vertex_origin_offsets_binary=_write_int_binary_payload(
                            Path(_native_preview_delta_output_path("_empty_origin_offsets.bin")), (0,)),
                        vertex_origin_parents_binary=_write_int_binary_payload(
                            Path(_native_preview_delta_output_path("_empty_origin_parents.bin")), ()),
                        vertex_origin_weights_binary=_write_f64_binary_payload(
                            Path(_native_preview_delta_output_path("_empty_origin_weights.bin")), ()),
                    )
                continue
            emit_helper_progress(
                HelperProgressEvent(
                    stage="uploading_parts",
                    done=req_idx + 1,
                    total=len(requested),
                    helper="cdmw-mesh-core.exe",
                )
            )
            session_submesh_kwargs: dict[str, object] = {
                "stop_event": stop_event,
                "timeout_seconds": effective_timeout,
            }
            if use_inactivity_watchdog:
                session_submesh_kwargs.update(inactivity_kwargs)
                session_submesh_kwargs["emit_progress"] = True
            session_id = _ensure_native_mesh_session_submesh(
                binary,
                mesh,
                submesh_index,
                **session_submesh_kwargs,
            )
            if not session_id:
                session_id = _ensure_native_mesh_session_submesh(
                    binary,
                    mesh,
                    submesh_index,
                    **session_submesh_kwargs,
                )
            if not session_id:
                return None
            job_submeshes.append(
                {
                    "index": submesh_index,
                    "session_id": session_id,
                    "vertices_output_path": _native_preview_delta_output_path("_snapshot_vertices.bin"),
                    "faces_output_path": _native_preview_delta_output_path("_snapshot_faces.bin"),
                    "source_face_indices_output_path": _native_preview_delta_output_path("_snapshot_source_faces.bin"),
                    "normals_output_path": _native_preview_delta_output_path("_snapshot_normals.bin"),
                    "uvs_output_path": _native_preview_delta_output_path("_snapshot_uvs.bin"),
                    "tangents_output_path": _native_preview_delta_output_path("_snapshot_tangents.bin"),
                    "tangent_signs_output_path": _native_preview_delta_output_path("_snapshot_tangent_signs.bin"),
                    "bone_counts_output_path": _native_preview_delta_output_path("_snapshot_bone_counts.bin"),
                    "bone_indices_output_path": _native_preview_delta_output_path("_snapshot_bone_indices.bin"),
                    "bone_weights_output_path": _native_preview_delta_output_path("_snapshot_bone_weights.bin"),
                    "source_vertex_map_output_path": _native_preview_delta_output_path("_snapshot_source_vertex_map.bin"),
                    "source_vertex_offsets_output_path": _native_preview_delta_output_path("_snapshot_source_vertex_offsets.bin"),
                    "_metadata": metadata,
                    "_vertex_count": vertex_count,
                    "_face_count": face_count,
                }
            )
        if job_submeshes:
            snapshot_payload: dict[str, object] = {
                "version": 1,
                "backend": NATIVE_MESH_CORE_BACKEND_ID,
                "operation": "snapshot_submeshes",
                "snapshot_id": snapshot_id,
                "submeshes": [
                    {key: value for key, value in item.items() if not str(key).startswith("_")}
                    for item in job_submeshes
                ],
            }
            if use_inactivity_watchdog:
                snapshot_payload["emit_progress"] = True
            report = _run_native_mesh_core_service_job(
                binary,
                "snapshot-submeshes-json",
                snapshot_payload,
                **_native_job_kwargs(
                    stop_event=stop_event,
                    timeout_seconds=effective_timeout,
                    **inactivity_kwargs,
                ),
            )
            if report is None:
                return None
            metadata_by_index = {
                int(item["index"]): (dict(item["_metadata"]), int(item["_vertex_count"]), int(item["_face_count"]))
                for item in job_submeshes
            }
            for raw_item in tuple(report.get("submeshes") or ()) if isinstance(report, Mapping) else ():
                if not isinstance(raw_item, Mapping):
                    continue
                submesh_index = _index(raw_item.get("index"))
                if submesh_index is None or submesh_index not in metadata_by_index:
                    continue
                metadata, expected_vertices, expected_faces = metadata_by_index[submesh_index]
                snapshot_item = _native_submesh_snapshot_item(
                    raw_item,
                    metadata=metadata,
                    expected_vertices=expected_vertices,
                    expected_faces=expected_faces,
                )
                if snapshot_item is None:
                    return None
                snapshot_items[submesh_index] = snapshot_item
        if set(snapshot_items) != set(requested):
            return None
        return {
            "kind": "native_submesh_snapshot",
            "mesh": _mesh_snapshot_metadata(mesh),
            "handle": _native_submesh_snapshot_handle(report if job_submeshes else None, snapshot_id),
            "submeshes": [snapshot_items[index] for index in sorted(snapshot_items)],
        }
    except (OSError, OverflowError, RuntimeError, ValueError) as exc:
        _note_native_job_failure("snapshot-submeshes-json", f"{type(exc).__name__}: {exc}", binary=binary)
        return None
