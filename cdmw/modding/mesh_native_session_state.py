from __future__ import annotations

from array import array
from collections import deque
import ctypes
from functools import wraps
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
import weakref
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence
from uuid import uuid4

from cdmw.modding.mesh_deformer import MeshFaceDeleteResult, MeshPartSplitResult, _EXTRA_SUBMESH_ATTRS, shader_masks_by_source_offset
from cdmw.modding.mesh_native_core_constants import (
    Face,
    NATIVE_MESH_CORE_BACKEND_ID,
    NATIVE_MESH_CORE_BINARY_NAME,
    NATIVE_MESH_HISTORY_VERTEX_DELTA_ATTR,
    NATIVE_SOURCE_DESCRIPTOR_ATTR,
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
from cdmw.modding.mesh_native_dispatch import _note_native_job_failure
from cdmw.modding.mesh_native_binary_io import _write_int_binary_payload
from cdmw.modding.mesh_vertex_extras import VERTEX_EXTRAS_ORIGINS_ATTR, has_vertex_extras, vertex_extras_origins
from cdmw.models import RunCancelled


def _proxy(name: str):
    def call(*args, **kwargs):
        return getattr(import_module("cdmw.modding.mesh_native_core"), name)(*args, **kwargs)

    return call

_iter_valid_submesh_indices = _proxy("_iter_valid_submesh_indices")
_native_mesh_core_service_enabled = _proxy("_native_mesh_core_service_enabled")
_native_mesh_core_service_known_for_binary = _proxy("_native_mesh_core_service_known_for_binary")
_native_mesh_core_service_running = _proxy("_native_mesh_core_service_running")
_put_i32_range_or_binary_payload = _proxy("_put_i32_range_or_binary_payload")
_put_source_vertex_map_payload = _proxy("_put_source_vertex_map_payload")
_put_source_vertex_offsets_payload = _proxy("_put_source_vertex_offsets_payload")
_run_native_mesh_core_service_job = _proxy("_run_native_mesh_core_service_job")
_snapshot_metadata_value = _proxy("_snapshot_metadata_value")
_source_descriptor_metadata = _proxy("_source_descriptor_metadata")
_write_bone_binary_payloads = _proxy("_write_bone_binary_payloads")
_write_f64_binary_payload = _proxy("_write_f64_binary_payload")
_write_face_binary_payload_with_source_indices = _proxy("_write_face_binary_payload_with_source_indices")
_write_vec2_binary_payload = _proxy("_write_vec2_binary_payload")
_write_vec3_binary_payload = _proxy("_write_vec3_binary_payload")


_native_mesh_core_session_cache_lock = threading.RLock()
_native_mesh_core_session_cache: dict[tuple[str, int], tuple[tuple[object, ...], str]] = {}
# The native copies the core holds for each mesh, and the meshes Python has let go of.
# A finalizer runs wherever the collector does, so it only appends to the deque; the
# next upload asks the core to drop those copies.
_native_mesh_slots: dict[str, set[str]] = {}
_released_mesh_tokens: deque[str] = deque()
_NATIVE_MESH_UPLOADED_LISTS_ATTR = "_cdmw_native_mesh_uploaded_lists"
_GEOMETRY_LIST_ATTRS = (
    "vertices", "faces", "normals", "uvs", "tangents", "tangent_signs",
    "bone_indices", "bone_weights", "source_vertex_map", "source_vertex_offsets",
)
# Mesh Editor sessions the resident core holds, and the ones it no longer holds
# although their owner may still take them for open: a job that timed out or
# was cancelled has its session closed in the core, and a core that ended or
# started again holds none. The mesh service asks before it uses a session and
# opens a lost one again; without this, Finish failed on "missing mesh editor
# session" for the rest of the edit (built-app passes 9 and 11, 2026-11-16).
_open_native_editor_sessions: set[str] = set()
_lost_native_editor_sessions: set[str] = set()
# Opening the same file again uses the same session name while the edit before it is still
# being saved and closed. The number tells which opening a name stands for now.
_native_editor_session_generations: dict[str, int] = {}
_native_editor_session_open_lock = threading.RLock()


def _clear_native_mesh_core_session_cache() -> None:
    with _native_mesh_core_session_cache_lock:
        _native_mesh_core_session_cache.clear()
        _native_mesh_slots.clear()
        _released_mesh_tokens.clear()
        _lost_native_editor_sessions.update(_open_native_editor_sessions)
        _open_native_editor_sessions.clear()


def _forget_native_mesh_core_session(session_id: str) -> None:
    """Drop one native session's entries; the next use opens it again."""

    with _native_mesh_core_session_cache_lock:
        for key in [key for key, (_signature, cached) in _native_mesh_core_session_cache.items() if cached == session_id]:
            _native_mesh_core_session_cache.pop(key, None)
        if session_id in _open_native_editor_sessions:
            _open_native_editor_sessions.discard(session_id)
            _lost_native_editor_sessions.add(session_id)


def _note_native_editor_session_opened(session_id: str) -> None:
    with _native_mesh_core_session_cache_lock:
        _lost_native_editor_sessions.discard(session_id)
        _open_native_editor_sessions.add(session_id)
        _native_editor_session_generations[session_id] = _native_editor_session_generations.get(session_id, 0) + 1


def _note_native_editor_session_closed(session_id: str) -> None:
    with _native_mesh_core_session_cache_lock:
        _lost_native_editor_sessions.discard(session_id)
        _open_native_editor_sessions.discard(session_id)


def native_mesh_editor_session_generation(session_id: str) -> int:
    """Which opening of this name the core holds, from 1; 0 when it was never opened."""

    with _native_mesh_core_session_cache_lock:
        return _native_editor_session_generations.get(str(session_id or ""), 0)


def native_mesh_editor_session_lost(session_id: str) -> bool:
    """True when the core no longer holds a session that was opened in it."""

    with _native_mesh_core_session_cache_lock:
        return str(session_id or "") in _lost_native_editor_sessions

class _UploadedLists:
    """The lists each part of one mesh had when its native copy was last made.

    Holding them keeps their identity: a list replaced twice can land on the address of
    the first, and an address alone then passes the old native copy for the new data.
    A copy of the mesh starts without them, so it gets a token and native copies of its own.
    """

    def __init__(self, token: str = "") -> None:
        self.token = token
        self.parts: dict[int, tuple[object, ...]] = {}

    def __deepcopy__(self, _memo: object) -> "_UploadedLists":
        return _UploadedLists()

    def __reduce__(self) -> tuple[object, ...]:
        return (_UploadedLists, ())


def _native_mesh_session_token(mesh: ParsedMesh) -> str:
    token = getattr(mesh, _NATIVE_MESH_SESSION_TOKEN_ATTR, "")
    uploaded = getattr(mesh, _NATIVE_MESH_UPLOADED_LISTS_ATTR, None)
    if isinstance(token, str) and token and isinstance(uploaded, _UploadedLists) and uploaded.token == token:
        return token
    token = f"py-mesh-{uuid4().hex}"
    try:
        setattr(mesh, _NATIVE_MESH_SESSION_TOKEN_ATTR, token)
        setattr(mesh, _NATIVE_MESH_UPLOADED_LISTS_ATTR, _UploadedLists(token))
        weakref.finalize(mesh, _released_mesh_tokens.append, token).atexit = False
    except Exception:
        return f"py-mesh-{uuid4().hex}"
    return token


def _uploaded_lists(submesh: object) -> tuple[object, ...]:
    return tuple(getattr(submesh, name, None) for name in _GEOMETRY_LIST_ATTRS)


def _current_native_mesh_session_id(mesh: ParsedMesh, submesh_index: int) -> str:
    """The native copy of one part, or "" when it is not what the part holds now."""

    submesh = mesh.submeshes[submesh_index]
    with _native_mesh_core_session_cache_lock:
        cached = _native_mesh_core_session_cache.get(_native_mesh_session_cache_key(mesh, submesh_index))
        uploaded = getattr(mesh, _NATIVE_MESH_UPLOADED_LISTS_ATTR, None)
        held = uploaded.parts.get(submesh_index) if isinstance(uploaded, _UploadedLists) else None
    if cached is None or held is None or cached[0] != _native_mesh_session_signature(submesh):
        return ""
    if any(now is not then for now, then in zip(_uploaded_lists(submesh), held)):
        return ""
    return str(cached[1] or "").strip()


def _uploaded_part_state(submesh: object) -> tuple[tuple[object, ...], tuple[object, ...]]:
    return _native_mesh_session_signature(submesh), _uploaded_lists(submesh)


def _record_native_mesh_session_submesh(
    mesh: ParsedMesh,
    submesh_index: int,
    session_id: str,
    state: tuple[tuple[object, ...], tuple[object, ...]] | None = None,
) -> None:
    """Note that the native copy ``session_id`` holds ``state``, or what the part holds now."""

    signature, lists = state or _uploaded_part_state(mesh.submeshes[submesh_index])
    with _native_mesh_core_session_cache_lock:
        key = _native_mesh_session_cache_key(mesh, submesh_index)
        _native_mesh_core_session_cache[key] = (signature, session_id)
        _native_mesh_slots.setdefault(key[0], set()).add(session_id)
        uploaded = getattr(mesh, _NATIVE_MESH_UPLOADED_LISTS_ATTR, None)
        if isinstance(uploaded, _UploadedLists):
            uploaded.parts[submesh_index] = lists


def _drop_released_native_meshes(binary: Path) -> None:
    """Free the native copies of meshes that no longer exist in Python."""

    slots: list[str] = []
    with _native_mesh_core_session_cache_lock:
        while _released_mesh_tokens:
            token = _released_mesh_tokens.popleft()
            slots.extend(sorted(_native_mesh_slots.pop(token, ())))
            for key in [key for key in tuple(_native_mesh_core_session_cache) if key[0] == token]:
                _native_mesh_core_session_cache.pop(key, None)
    for session_id in slots:
        report = _run_native_mesh_core_service_job(
            binary,
            "mesh-session-json",
            {
                "version": 1,
                "backend": NATIVE_MESH_CORE_BACKEND_ID,
                "operation": "clear",
                "session_id": session_id,
            },
            timeout_seconds=5.0,
        )
        if report is None:
            return


def _native_payload_session_ids(value: object) -> set[str]:
    found: set[str] = set()
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, Mapping):
            session_id = item.get("session_id")
            if isinstance(session_id, str) and session_id:
                found.add(session_id)
            pending.extend(part for part in item.values() if isinstance(part, (Mapping, list, tuple)))
        elif isinstance(item, (list, tuple)) and item and isinstance(item[0], Mapping):
            pending.extend(item)
    return found


def _forget_native_mesh_copies_in_payload(payload: object) -> None:
    """A job that failed, timed out or was cancelled may have changed the copies it was given.

    The next use uploads those parts again from Python, which still holds what the user sees.
    """

    session_ids = _native_payload_session_ids(payload)
    with _native_mesh_core_session_cache_lock:
        for key in [
            key for key, (_signature, cached) in tuple(_native_mesh_core_session_cache.items()) if cached in session_ids
        ]:
            _native_mesh_core_session_cache.pop(key, None)


def _forgets_native_copies_when_refused(apply_report):
    """The core has already made the edit when its report is refused; Python has not."""

    @wraps(apply_report)
    def call(mesh: ParsedMesh, *args, **kwargs):
        applied = False
        try:
            result = apply_report(mesh, *args, **kwargs)
            applied = result is not None
            return result
        finally:
            if not applied:
                _invalidate_native_mesh_session_submeshes(mesh, range(len(mesh.submeshes)))

    return call

def _native_mesh_session_cache_key(mesh: ParsedMesh, submesh_index: int) -> tuple[str, int]:
    return (_native_mesh_session_token(mesh), int(submesh_index))

def _native_mesh_session_id(mesh: ParsedMesh, submesh_index: int) -> str:
    return f"{_native_mesh_session_token(mesh)}-{int(submesh_index)}"

def _cached_native_mesh_session_submesh(mesh: ParsedMesh, submesh_index: int) -> str | None:
    if not 0 <= int(submesh_index) < len(getattr(mesh, "submeshes", ()) or ()):
        return None
    return _current_native_mesh_session_id(mesh, int(submesh_index)) or None

def _native_mesh_session_signature(submesh: object) -> tuple[object, ...]:
    vertices = getattr(submesh, "vertices", ()) or ()
    faces = getattr(submesh, "faces", ()) or ()
    normals = getattr(submesh, "normals", ()) or ()
    uvs = getattr(submesh, "uvs", ()) or ()
    tangents = getattr(submesh, "tangents", ()) or ()
    tangent_signs = getattr(submesh, "tangent_signs", ()) or ()
    bone_indices = getattr(submesh, "bone_indices", ()) or ()
    bone_weights = getattr(submesh, "bone_weights", ()) or ()
    source_vertex_map = getattr(submesh, "source_vertex_map", ()) or ()
    source_vertex_offsets = getattr(submesh, "source_vertex_offsets", ()) or ()
    extra_attrs = tuple(
        (attr_name, _snapshot_metadata_value(getattr(submesh, attr_name)))
        for attr_name in _EXTRA_SUBMESH_ATTRS
        if hasattr(submesh, attr_name)
    )
    return (
        str(getattr(submesh, "name", "") or ""),
        str(getattr(submesh, "material", "") or ""),
        str(getattr(submesh, "texture", "") or ""),
        extra_attrs,
        len(vertices),
        len(faces),
        id(vertices),
        id(faces),
        len(normals),
        id(normals),
        len(uvs),
        id(uvs),
        len(tangents),
        id(tangents),
        len(tangent_signs),
        id(tangent_signs),
        len(bone_indices),
        id(bone_indices),
        len(bone_weights),
        id(bone_weights),
        len(source_vertex_map),
        id(source_vertex_map),
        len(source_vertex_offsets),
        id(source_vertex_offsets),
    )

def _mark_native_mesh_session_submeshes_current(mesh: ParsedMesh, submesh_indices: object) -> None:
    with _native_mesh_core_session_cache_lock:
        for index in _iter_valid_submesh_indices(mesh, submesh_indices):
            key = _native_mesh_session_cache_key(mesh, index)
            cached = _native_mesh_core_session_cache.get(key)
            if cached is None:
                continue
            _record_native_mesh_session_submesh(mesh, index, cached[1])

def _invalidate_native_mesh_session_submeshes(mesh: ParsedMesh, submesh_indices: object) -> None:
    uploaded = getattr(mesh, _NATIVE_MESH_UPLOADED_LISTS_ATTR, None)
    with _native_mesh_core_session_cache_lock:
        for index in _iter_valid_submesh_indices(mesh, submesh_indices):
            _native_mesh_core_session_cache.pop(_native_mesh_session_cache_key(mesh, index), None)
            if isinstance(uploaded, _UploadedLists):
                uploaded.parts.pop(index, None)

def invalidate_native_mesh_session_submeshes(mesh: ParsedMesh, submesh_indices: object) -> None:
    _invalidate_native_mesh_session_submeshes(mesh, submesh_indices)

def _native_mesh_session_store_item(submesh: SubMesh, submesh_index: int, prefix: Path) -> dict[str, object] | None:
    provenance = getattr(submesh, "topology_provenance", None)
    valid_provenance = isinstance(provenance, SubmeshTopologyProvenance) and not validate_topology_provenance(
        provenance, output_vertex_count=len(submesh.vertices), output_face_count=len(submesh.faces),
    )
    if not submesh.vertices and not valid_provenance:
        return None
    vertex_count = len(submesh.vertices)
    faces_binary, source_face_indices = _write_face_binary_payload_with_source_indices(
        prefix.with_name(prefix.name + "_faces.bin"),
        submesh.faces,
        vertex_count,
    )
    item: dict[str, object] = {
        "index": submesh_index,
        "name": str(getattr(submesh, "name", "") or ""),
        "material": str(getattr(submesh, "material", "") or ""),
        "texture": str(getattr(submesh, "texture", "") or ""),
        "vertices_binary": _write_vec3_binary_payload(prefix.with_name(prefix.name + "_vertices.bin"), submesh.vertices),
        "faces_binary": faces_binary,
    }
    if valid_provenance:
        offsets = [0]
        parents, weights = [], []
        for origin in provenance.vertex_origins:
            parents.extend(origin.parents)
            weights.extend(origin.weights)
            offsets.append(len(parents))
        item.update(
            topology_contract=provenance.version,
            topology_original_vertex_count=provenance.original_vertex_count,
            topology_original_face_count=provenance.original_face_count,
            vertex_origin_offsets_binary=_write_int_binary_payload(prefix.with_name(prefix.name + "_origin_offsets.bin"), offsets),
            vertex_origin_parents_binary=_write_int_binary_payload(prefix.with_name(prefix.name + "_origin_parents.bin"), parents),
            vertex_origin_weights_binary=_write_f64_binary_payload(prefix.with_name(prefix.name + "_origin_weights.bin"), weights),
        )
        source_face_indices = provenance.face_origins
    elif len(source_face_indices) != len(submesh.faces):
        # Unusable rows were left out: a selection still names the rows of the full list.
        item["source_faces_are_input_rows"] = True
    extra_attrs = {
        attr_name: _snapshot_metadata_value(getattr(submesh, attr_name))
        for attr_name in _EXTRA_SUBMESH_ATTRS
        if hasattr(submesh, attr_name)
    }
    extra_attrs[NATIVE_SOURCE_DESCRIPTOR_ATTR] = _source_descriptor_metadata(submesh)
    extras_origins = vertex_extras_origins(submesh) if has_vertex_extras(submesh) else None
    if extras_origins is not None:
        extra_attrs[VERTEX_EXTRAS_ORIGINS_ATTR] = extras_origins
    # Native history must retain the source-addressed masks even when the
    # current Python Part has no vertices from which to recover them.
    masks = shader_masks_by_source_offset(submesh)
    if masks:
        extra_attrs["shader_masks_by_source_offset"] = {
            str(offset): value for offset, value in masks.items()
        }
    if extra_attrs:
        item["extra_attrs"] = extra_attrs
    _put_i32_range_or_binary_payload(
        item,
        values=source_face_indices,
        start_key="source_face_start",
        count_key="source_face_count",
        binary_key="source_face_indices_binary",
        binary_path=prefix.with_name(prefix.name + "_source_faces.bin"),
        max_count=provenance.original_face_count if valid_provenance else len(submesh.faces),
    )
    if len(submesh.normals) == len(submesh.vertices):
        item["normals_binary"] = _write_vec3_binary_payload(
            prefix.with_name(prefix.name + "_normals.bin"),
            submesh.normals,
            fallback=0.0,
        )
    if len(submesh.uvs) == len(submesh.vertices):
        item["uvs_binary"] = _write_vec2_binary_payload(prefix.with_name(prefix.name + "_uvs.bin"), submesh.uvs)
    if len(getattr(submesh, "tangents", ()) or ()) == len(submesh.vertices):
        item["tangents_binary"] = _write_vec3_binary_payload(
            prefix.with_name(prefix.name + "_tangents.bin"),
            getattr(submesh, "tangents", ()) or (),
            fallback=0.0,
        )
    if len(getattr(submesh, "tangent_signs", ()) or ()) == len(submesh.vertices):
        item["tangent_signs_binary"] = _write_f64_binary_payload(
            prefix.with_name(prefix.name + "_tangent_signs.bin"),
            getattr(submesh, "tangent_signs", ()) or (),
        )
    if (
        len(getattr(submesh, "bone_indices", ()) or ()) == len(submesh.vertices)
        and len(getattr(submesh, "bone_weights", ()) or ()) == len(submesh.vertices)
    ):
        bone_payload = _write_bone_binary_payloads(
            prefix,
            getattr(submesh, "bone_indices", ()) or (),
            getattr(submesh, "bone_weights", ()) or (),
        )
        if bone_payload is not None:
            item.update(bone_payload)
    if len(getattr(submesh, "source_vertex_map", ()) or ()) == len(submesh.vertices):
        _put_source_vertex_map_payload(item, prefix, getattr(submesh, "source_vertex_map", ()) or ())
    if len(getattr(submesh, "source_vertex_offsets", ()) or ()) == len(submesh.vertices):
        _put_source_vertex_offsets_payload(item, prefix, getattr(submesh, "source_vertex_offsets", ()) or ())
    return item

def _ensure_native_mesh_session_submesh(
    binary: Path,
    mesh: ParsedMesh,
    submesh_index: int,
    *,
    stop_event: threading.Event | None = None,
    timeout_seconds: float,
    inactivity_timeout_seconds: float | None = None,
    max_total_timeout_seconds: float | None = None,
    emit_progress: bool = False,
) -> str | None:
    if not _native_mesh_core_service_enabled(stop_event=stop_event):
        return None
    if not _native_mesh_core_service_running(binary):
        _clear_native_mesh_core_session_cache()
    if not 0 <= submesh_index < len(mesh.submeshes):
        return None
    submesh = mesh.submeshes[submesh_index]
    current = _current_native_mesh_session_id(mesh, submesh_index)
    if current:
        return current
    _invalidate_native_mesh_session_submeshes(mesh, (submesh_index,))
    _drop_released_native_meshes(binary)
    session_id = _native_mesh_session_id(mesh, submesh_index)
    uploaded_state = _uploaded_part_state(submesh)
    try:
        with tempfile.TemporaryDirectory(prefix="cdmw_mesh_core_session_") as sidecar_root_raw:
            sidecar_root = Path(sidecar_root_raw)
            prefix = sidecar_root / f"session_{submesh_index}"
            item = _native_mesh_session_store_item(submesh, submesh_index, prefix)
            if item is None:
                return None
            service_kwargs: dict[str, object] = {"timeout_seconds": timeout_seconds}
            if stop_event is not None:
                service_kwargs["stop_event"] = stop_event
            if inactivity_timeout_seconds is not None:
                service_kwargs["inactivity_timeout_seconds"] = inactivity_timeout_seconds
            if max_total_timeout_seconds is not None:
                service_kwargs["max_total_timeout_seconds"] = max_total_timeout_seconds
            request_payload: dict[str, object] = {
                "version": 1,
                "backend": NATIVE_MESH_CORE_BACKEND_ID,
                "operation": "store",
                "session_id": session_id,
                "submeshes": [item],
            }
            if emit_progress or inactivity_timeout_seconds is not None:
                request_payload["emit_progress"] = True
            report = _run_native_mesh_core_service_job(
                binary,
                "mesh-session-json",
                request_payload,
                **service_kwargs,
            )
    except (OSError, OverflowError, RuntimeError, ValueError) as exc:
        _note_native_job_failure("mesh-session-json", f"{type(exc).__name__}: {exc}", binary=binary)
        return None
    if report is None:
        return None
    if _native_mesh_core_service_known_for_binary(binary) and not _native_mesh_core_service_running(binary):
        return None
    _record_native_mesh_session_submesh(mesh, submesh_index, session_id, uploaded_state)
    return session_id
