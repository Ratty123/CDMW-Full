"""OBJ and binary FBX 7.4 exporter for parsed mesh data.

Exports ParsedMesh objects from mesh_parser to standard 3D formats:
  - OBJ + MTL (Wavefront, universally supported)
  - FBX binary 7.4 (Blender, Maya, 3ds Max, Unity, Unreal Engine)

No external libraries required — pure Python binary FBX writer.
"""

from __future__ import annotations

import io
import copy
import json
import os
import struct
import tempfile
import zlib
import math
import hashlib
from dataclasses import asdict
from pathlib import Path, PurePath
from datetime import UTC, datetime
from typing import Mapping, Optional, Sequence

from cdmw.blender_addon.cdmw_blender_bridge.core.textures import texture_limit
from cdmw.core.atomic_file import atomic_write_bytes, atomic_write_text

from .mesh_asset import mesh_skinning_contract
from .mesh_export_source_identity import mesh_export_original_data, mesh_export_source_identity
from .mesh_parser import ParsedMesh, SubMesh
from .mesh_interchange_materials import interchange_report, material_fbx_payload, prepare_interchange_material, prepare_legacy_material
from .scene_geometry_utils import _bake_interchange_coordinates, _identity_matrix
from .logging import get_logger

logger = get_logger("core.mesh_exporter")

_OBJ_ROUNDTRIP_SIDECAR_FORMAT = "mesh_roundtrip_manifest_v2"
_OBJ_ROUNDTRIP_SCHEMA_VERSION = 1
_OBJ_ROUNDTRIP_TOOL_VERSION = "cdmw_mesh_roundtrip_manifest_v2"
_OBJ_ROUNDTRIP_ALLOWED_EDIT_OPERATIONS = (
    "replace_positions_same_count",
    "replace_normals_same_count",
    "replace_uv0_same_count",
    "scale_vertices",
    "translate_vertices",
    "rotate_vertices",
    "recompute_bounds",
)

def _obj_roundtrip_sidecar_path(obj_path: str | Path) -> Path:
    return Path(f"{obj_path}.meta.json")


def _exports_edited_topology(submesh: SubMesh) -> bool:
    """Whether vertices were added, removed or copied, so they do not name the game file's own."""

    return bool(getattr(submesh, "_cdmw_edited_topology", False)) or any(
        isinstance(value, int) and value < 0 for value in getattr(submesh, "source_vertex_map", ()) or ())


def _coerce_submesh_source_vertex_map(submesh: SubMesh) -> list[int]:
    """The game file's vertex of each exported vertex. An edited part numbers its own."""

    raw_map = list(getattr(submesh, "source_vertex_map", ()) or ())
    vertex_count = len(getattr(submesh, "vertices", ()) or ())
    if len(raw_map) == vertex_count and not _exports_edited_topology(submesh):
        return [
            int(value) if isinstance(value, (int, float)) else -1
            for value in raw_map
        ]
    return list(range(vertex_count))


def _mesh_asset_id(mesh: ParsedMesh, source_identity: dict[str, object]) -> str:
    source_path = str(getattr(mesh, "path", "") or "").strip()
    if source_path:
        return Path(source_path).stem
    source_hash = str(source_identity.get("source_asset_hash", "") or "")
    return source_hash[:16]


def _mesh_parse_confidence(mesh: ParsedMesh) -> str:
    raw = str(getattr(mesh, "_cdmw_mesh_asset_parse_confidence", "") or "").strip()
    if raw:
        return raw
    submeshes = tuple(getattr(mesh, "submeshes", ()) or ())
    if not submeshes:
        return "failed"
    if all(
        len(getattr(submesh, "source_vertex_offsets", ()) or ()) == len(getattr(submesh, "vertices", ()) or ())
        and int(getattr(submesh, "source_vertex_stride", 0) or 0) > 0
        for submesh in submeshes
    ):
        return "exact"
    return "inferred"


def _submesh_bounds(submesh: SubMesh) -> list[list[float]]:
    vertices = list(getattr(submesh, "vertices", ()) or ())
    if not vertices:
        return [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]
    return [
        [float(min(vertex[axis] for vertex in vertices)) for axis in range(3)],
        [float(max(vertex[axis] for vertex in vertices)) for axis in range(3)],
    ]


def _lod_bounds(submeshes: object) -> list[list[float]]:
    vertices = [
        vertex
        for submesh in tuple(submeshes or ())
        for vertex in tuple(getattr(submesh, "vertices", ()) or ())
    ]
    if not vertices:
        return [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]
    return [
        [float(min(vertex[axis] for vertex in vertices)) for axis in range(3)],
        [float(max(vertex[axis] for vertex in vertices)) for axis in range(3)],
    ]


def _mesh_material_slots_payload(mesh: ParsedMesh) -> list[dict[str, object]]:
    raw_slots = tuple(getattr(mesh, "_cdmw_mesh_asset_material_slots", ()) or getattr(mesh, "material_slots", ()) or ())
    if raw_slots:
        return [
            {
                "index": _int_attr(getattr(slot, "index", None), index),
                "name": str(getattr(slot, "name", "") or "").strip(),
                "texture": str(getattr(slot, "texture", "") or "").strip(),
            }
            for index, slot in enumerate(raw_slots)
        ]
    return [
        {
            "index": index,
            "name": str(submesh.material or submesh.name or "").strip(),
            "texture": str(submesh.texture or "").strip(),
        }
        for index, submesh in enumerate(tuple(getattr(mesh, "submeshes", ()) or ()))
    ]


def _mesh_unknown_sections_payload(mesh: ParsedMesh) -> list[dict[str, object]]:
    raw_sections = tuple(getattr(mesh, "_cdmw_mesh_asset_unknown_sections", ()) or getattr(mesh, "unknown_sections", ()) or ())
    result: list[dict[str, object]] = []
    for index, section in enumerate(raw_sections):
        if isinstance(section, dict):
            name = str(section.get("name", "") or "").strip()
            offset = _int_attr(section.get("offset", -1))
            size = _int_attr(section.get("size", 0), 0)
            section_index = _int_attr(section.get("index", index), index)
        elif isinstance(section, (list, tuple)):
            name = str(section[0] if len(section) > 0 else "").strip()
            offset = _int_attr(section[1] if len(section) > 1 else -1)
            size = _int_attr(section[2] if len(section) > 2 else 0, 0)
            section_index = _int_attr(section[3] if len(section) > 3 else index, index)
        else:
            name = str(getattr(section, "name", "") or "").strip()
            offset = _int_attr(getattr(section, "offset", -1))
            size = _int_attr(getattr(section, "size", 0), 0)
            section_index = _int_attr(getattr(section, "index", index), index)
        if offset < 0 and size <= 0 and not name:
            continue
        result.append({"name": name, "offset": offset, "size": size, "index": section_index})
    return result


def _metadata_json_safe(value: object) -> object:
    if isinstance(value, bytes):
        return {"byte_count": len(value)}
    if isinstance(value, dict):
        return {str(key): _metadata_json_safe(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_metadata_json_safe(item) for item in value]
    if isinstance(value, set):
        return sorted((_metadata_json_safe(item) for item in value), key=repr)
    return value


def _submesh_unknown_fields_payload(submesh: SubMesh) -> dict[str, object]:
    raw_fields = getattr(submesh, "unknown_fields", None)
    if not isinstance(raw_fields, dict) or not raw_fields:
        return {}
    return {"unknown_fields": _metadata_json_safe(raw_fields)}


def _submesh_source_index_map(submesh: SubMesh) -> list[int]:
    source_count = int(getattr(submesh, "source_index_count", 0) or 0)
    index_count = source_count if source_count > 0 else len(getattr(submesh, "faces", ()) or ()) * 3
    return list(range(index_count))


def _metadata_value(source: object, key: str, default: object = None) -> object:
    if isinstance(source, dict):
        return source.get(key, default)
    return getattr(source, key, default)


def _int_attr(value: object, default: int = -1) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return default


def _submesh_bone_layout(submesh: SubMesh) -> dict[str, object]:
    index_rows = tuple(getattr(submesh, "bone_indices", ()) or ())
    weight_rows = tuple(getattr(submesh, "bone_weights", ()) or ())
    row_count = max(len(index_rows), len(weight_rows))
    max_influences = 0
    for row_index in range(row_count):
        index_row = index_rows[row_index] if row_index < len(index_rows) else ()
        weight_row = weight_rows[row_index] if row_index < len(weight_rows) else ()
        max_influences = max(max_influences, _bone_row_width(index_row), _bone_row_width(weight_row))
    return {
        "has_bones": max_influences > 0,
        "vertex_count": row_count,
        "max_influences": max_influences,
    }


def _bone_row_width(value: object) -> int:
    if value is None:
        return 0
    if isinstance(value, (str, bytes)):
        return 1 if value else 0
    try:
        return len(tuple(value))  # type: ignore[arg-type]
    except TypeError:
        return 1


def _submesh_raw_vertex_records_payload(submesh: SubMesh, original_data: bytes) -> dict[str, object]:
    stride = int(getattr(submesh, "source_vertex_stride", 0) or 0)
    offsets = tuple(int(value) for value in tuple(getattr(submesh, "source_vertex_offsets", ()) or ()))
    if not original_data or stride <= 0 or not offsets or _exports_edited_topology(submesh):
        return {}
    records = [
        original_data[offset : offset + stride]
        for offset in offsets
        if offset >= 0 and offset + stride <= len(original_data)
    ]
    if len(records) != len(offsets):
        return {}
    return {
        "raw_vertex_record_count": len(records),
        "raw_vertex_record_stride": stride,
        "raw_vertex_records_sha256": hashlib.sha256(b"".join(records)).hexdigest(),
    }


def _sidecar_source_index_map(submesh: SubMesh, asset_submesh: object | None) -> list[int]:
    raw_map = _metadata_value(asset_submesh, "source_index_map", ()) if asset_submesh is not None else ()
    if raw_map:
        return [int(value) for value in tuple(raw_map or ())]
    return _submesh_source_index_map(submesh)


def _sidecar_original_index_count(submesh: SubMesh, asset_submesh: object | None) -> int:
    if asset_submesh is not None:
        index_buffer = _metadata_value(asset_submesh, "index_buffer")
        asset_count = _int_attr(_metadata_value(index_buffer, "original_count"), 0)
        if asset_count > 0:
            return asset_count
    source_count = _int_attr(getattr(submesh, "source_index_count", 0), 0)
    if source_count > 0:
        return source_count
    return len(tuple(getattr(submesh, "faces", ()) or ())) * 3


def _sidecar_submesh_contract(
    lod_index: int,
    submesh_index: int,
    submesh: SubMesh,
    original_data: bytes,
    *,
    asset_submesh: object | None = None,
    resolved_material: Mapping[str, object] | None = None,
) -> dict[str, object]:
    vertices = tuple(getattr(submesh, "vertices", ()) or ())
    faces = tuple(getattr(submesh, "faces", ()) or ())
    source_offsets = tuple(getattr(submesh, "source_vertex_offsets", ()) or ())
    asset_vertex_offset = _int_attr(_metadata_value(asset_submesh, "original_vertex_offset"), -1)
    payload = {
        "submesh_index": submesh_index,
        "stable_id": str(_metadata_value(asset_submesh, "stable_id", "") or f"lod{lod_index}_submesh{submesh_index}"),
        "name": str(submesh.name or "").strip(),
        "material_slot_index": _int_attr(_metadata_value(asset_submesh, "material_slot_index"), submesh_index),
        "material": str(submesh.material or "").strip(),
        "texture": str(submesh.texture or "").strip(),
        "original_vertex_count": len(vertices),
        "original_index_count": _sidecar_original_index_count(submesh, asset_submesh),
        "exported_index_count": len(faces) * 3,
        "original_vertex_stride": _int_attr(
            _metadata_value(asset_submesh, "original_vertex_stride"),
            int(getattr(submesh, "source_vertex_stride", 0) or 0),
        ),
        "original_vertex_offset": asset_vertex_offset if asset_vertex_offset >= 0 else (int(source_offsets[0]) if source_offsets else -1),
        "original_index_offset": _int_attr(
            _metadata_value(asset_submesh, "original_index_offset"),
            _int_attr(getattr(submesh, "source_index_offset", -1)),
        ),
        "original_descriptor_offset": _int_attr(
            _metadata_value(asset_submesh, "original_descriptor_offset"),
            _int_attr(getattr(submesh, "source_descriptor_offset", -1)),
        ),
        "source_vertex_map": _coerce_submesh_source_vertex_map(submesh),
        "source_index_map": _sidecar_source_index_map(submesh, asset_submesh),
        "bounds": _metadata_json_safe(_metadata_value(asset_submesh, "bounds")) if asset_submesh is not None else _submesh_bounds(submesh),
        "bone_layout": _submesh_bone_layout(submesh),
    }
    from .mesh_interchange_materials import interchange_metadata_payload
    payload.update(interchange_metadata_payload(submesh, resolved_material=resolved_material))
    payload.update(_submesh_raw_vertex_records_payload(submesh, original_data))
    payload.update(_submesh_unknown_fields_payload(submesh))
    if _exports_edited_topology(submesh):
        payload["edited_topology"] = True
        payload["original_vertex_offset"] = -1
    return payload


def _sidecar_lods(
    mesh: ParsedMesh,
    original_data: bytes,
    *,
    resolved_materials: Sequence[Mapping[str, object]] | None = None,
) -> list[dict[str, object]]:
    raw_lods = tuple(getattr(mesh, "lod_levels", ()) or ())
    source_lods = raw_lods if raw_lods else (tuple(getattr(mesh, "submeshes", ()) or ()),)
    asset_lods = tuple(getattr(mesh, "_cdmw_mesh_asset_lods", ()) or ())
    payload: list[dict[str, object]] = []
    for lod_index, submeshes in enumerate(source_lods):
        asset_lod = asset_lods[lod_index] if lod_index < len(asset_lods) else None
        asset_submeshes = tuple(_metadata_value(asset_lod, "submeshes", ()) or ()) if asset_lod is not None else ()
        lod_payload = {
            "lod_index": lod_index,
            "name": str(_metadata_value(asset_lod, "name", "") or f"lod{lod_index}"),
            "original_section_offset": _int_attr(_metadata_value(asset_lod, "original_section_offset"), -1),
            "original_section_size": _int_attr(_metadata_value(asset_lod, "original_section_size"), 0),
            "bounds": _metadata_json_safe(_metadata_value(asset_lod, "bounds", _lod_bounds(submeshes))),
            "metadata": _metadata_json_safe(_metadata_value(asset_lod, "metadata", {})),
            "submeshes": [
                _sidecar_submesh_contract(
                    lod_index,
                    submesh_index,
                    submesh,
                    original_data,
                    asset_submesh=asset_submeshes[submesh_index] if submesh_index < len(asset_submeshes) else None,
                    resolved_material=(
                        resolved_materials[submesh_index]
                        if lod_index == 0 and resolved_materials is not None and submesh_index < len(resolved_materials)
                        else None
                    ),
                )
                for submesh_index, submesh in enumerate(tuple(submeshes or ()))
            ],
        }
        payload.append(lod_payload)
    return payload


def _sidecar_import_rules(mesh: ParsedMesh, source_identity: dict[str, object]) -> dict[str, object]:
    return {
        "allow_position_edit": True,
        "allow_normal_edit": True,
        "allow_uv_edit": True,
        "allow_topology_change": False,
        "preserve_bone_weights": any(bool(_submesh_bone_layout(submesh).get("has_bones")) for submesh in tuple(getattr(mesh, "submeshes", ()) or ())),
        "require_source_asset_hash": bool(source_identity.get("source_asset_hash")),
    }


def _roundtrip_contract_payload(
    mesh: ParsedMesh,
    *,
    resolved_materials: Sequence[Mapping[str, object]] | None = None,
) -> dict[str, object]:
    original_data = mesh_export_original_data(mesh)
    source_identity = mesh_export_source_identity(mesh)
    rules = _sidecar_import_rules(mesh, source_identity)
    payload = {
        "schema_version": _OBJ_ROUNDTRIP_SCHEMA_VERSION,
        "tool_version": _OBJ_ROUNDTRIP_TOOL_VERSION,
        **source_identity,
        "asset_id": _mesh_asset_id(mesh, source_identity),
        "parse_confidence": _mesh_parse_confidence(mesh),
        "skeleton_info": mesh_skinning_contract(mesh),
        "material_slots": _mesh_material_slots_payload(mesh),
        "unknown_sections": _mesh_unknown_sections_payload(mesh),
        "lods": _sidecar_lods(mesh, original_data, resolved_materials=resolved_materials),
        "import_rules": rules,
        "rules": rules,
        "allowed_edit_operations": list(_OBJ_ROUNDTRIP_ALLOWED_EDIT_OPERATIONS),
    }
    appearance = getattr(mesh, "_cdmw_neutral_appearance", None)
    if appearance is not None:
        payload["neutral_appearance"] = {"version": 1, **asdict(appearance)}
    return payload


def _roundtrip_manifest_extra_payload(
    mesh: ParsedMesh,
    extra_payload: Optional[dict],
    *,
    resolved_materials: Sequence[Mapping[str, object]] | None = None,
) -> dict[str, object]:
    payload = _roundtrip_contract_payload(mesh, resolved_materials=resolved_materials)
    for attr in ("interchange_nodes", "interchange_animations"):
        if getattr(mesh, attr, None):
            payload[attr] = copy.deepcopy(getattr(mesh, attr))
    if extra_payload:
        payload.update(extra_payload)
    return payload


def _build_roundtrip_manifest_payload(
    mesh: ParsedMesh,
    export_path: str,
    *,
    companion_path: str = "",
    extra_payload: Optional[dict] = None,
    resolved_materials: Sequence[Mapping[str, object]] | None = None,
) -> dict:
    from .mesh_interchange_materials import interchange_metadata_payload
    original_data = mesh_export_original_data(mesh)
    payload = {
        "format": _OBJ_ROUNDTRIP_SIDECAR_FORMAT,
        "schema_version": _OBJ_ROUNDTRIP_SCHEMA_VERSION,
        "source_path": str(mesh.path or "").strip(),
        "source_format": str(mesh.format or "").strip(),
        "export_path": Path(export_path).name,
        "companion_filename": Path(companion_path).name if companion_path else "",
        "exported_utc": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "roundtrip_policy": {
            "primary_workflow": "obj_first",
            "default_import_policy": "auto-fix safe, warn risky",
        },
        "submeshes": [
            {
                "index": index,
                "name": str(submesh.name or "").strip(),
                "material": str(submesh.material or "").strip(),
                "texture": str(submesh.texture or "").strip(),
                "vertex_count": len(submesh.vertices),
                "face_count": len(submesh.faces),
                "original_vertex_stride": int(getattr(submesh, "source_vertex_stride", 0) or 0),
                "source_vertex_map": _coerce_submesh_source_vertex_map(submesh),
                **interchange_metadata_payload(
                    submesh,
                    resolved_material=(
                        resolved_materials[index]
                        if resolved_materials is not None and index < len(resolved_materials)
                        else None
                    ),
                ),
                **_submesh_raw_vertex_records_payload(submesh, original_data),
                **_submesh_unknown_fields_payload(submesh),
            }
            for index, submesh in enumerate(mesh.submeshes)
        ],
    }
    payload.update(_roundtrip_manifest_extra_payload(mesh, extra_payload, resolved_materials=resolved_materials))
    return payload


def write_roundtrip_manifest(
    mesh: ParsedMesh,
    export_path: str | Path,
    *,
    companion_path: str | Path = "",
    extra_payload: Optional[dict] = None,
    resolved_materials: Sequence[Mapping[str, object]] | None = None,
) -> Path:
    sidecar_path = _obj_roundtrip_sidecar_path(export_path)
    try:
        from .mesh_native_core import write_native_obj_roundtrip_manifest
    except Exception:
        write_native_obj_roundtrip_manifest = None
    if write_native_obj_roundtrip_manifest is not None:
        try:
            if write_native_obj_roundtrip_manifest(
                mesh,
                export_path,
                companion_path=companion_path,
                extra_payload=_roundtrip_manifest_extra_payload(
                    mesh, extra_payload, resolved_materials=resolved_materials
                ),
            ):
                return sidecar_path
        except Exception:
            pass
    payload = _build_roundtrip_manifest_payload(
        mesh,
        str(export_path),
        companion_path=str(companion_path or ""),
        extra_payload=extra_payload,
        resolved_materials=resolved_materials,
    )
    atomic_write_text(sidecar_path, json.dumps(payload, indent=2))
    return sidecar_path


# ═══════════════════════════════════════════════════════════════════════
#  OBJ EXPORTER
# ═══════════════════════════════════════════════════════════════════════

def _export_obj_native(
    mesh: ParsedMesh,
    obj_path: str,
    mtl_path: str,
    base: str,
    scale: float,
    *,
    manifest_path: str | Path = "",
    extra_payload: Optional[dict] = None,
) -> bool:
    try:
        from .mesh_native_core import export_native_obj
    except Exception:
        return False
    return export_native_obj(
        mesh,
        obj_path,
        base_name=base,
        mtl_filename=os.path.basename(mtl_path),
        scale=scale,
        manifest_path=manifest_path,
        extra_payload=_roundtrip_manifest_extra_payload(mesh, extra_payload),
    )


def resolve_limited_layers(mesh: ParsedMesh, limit: int) -> ParsedMesh:
    """Keep all writers, their sidecars and edit-session readback on one bake."""
    if not limit:
        return mesh
    from .material_layer_bake import prebake_preview_core_materials, resolve_glb_layer_bake_max_size
    from .mesh_interchange_materials import interchange_material

    bake_size = resolve_glb_layer_bake_max_size(mesh.submeshes, max_size=limit)
    prebaked = prebake_preview_core_materials(mesh.submeshes, max_size=bake_size)
    resolved = {}
    for index, part in enumerate(mesh.submeshes):
        overrides = getattr(part, "preview_native_material_overrides", None) or {}
        if not part.interchange_material and isinstance(overrides, Mapping) and overrides.get("preview_core_material_source"):
            resolved[id(part)] = copy.copy(part)
            resolved[id(part)].interchange_material = interchange_material(
                part, bake_max_size=bake_size, prebaked=prebaked.get(index),
            )
    if not resolved:
        return mesh
    result = copy.copy(mesh)
    result.submeshes = [resolved.get(id(part), part) for part in mesh.submeshes]
    if mesh.lod_levels:
        result.lod_levels = [[resolved.get(id(part), part) for part in lod] for lod in mesh.lod_levels]
    return result


def export_obj(mesh: ParsedMesh, output_dir: str, name: str = "",
               split_submeshes: bool = False, scale: float = 1.0,
               *, extra_payload: Optional[dict] = None, texture_max_dimension: int = 0) -> list[str]:
    """Export mesh to OBJ + MTL files.

    Args:
        mesh: Parsed mesh data.
        output_dir: Directory to write files.
        name: Base filename (without extension). Defaults to mesh path stem.
        split_submeshes: If True, write each submesh as a separate OBJ file.
        scale: Scale factor applied to all vertices.

    Returns:
        List of output file paths.
    """
    os.makedirs(output_dir, exist_ok=True)
    base = name or Path(mesh.path).stem

    if split_submeshes:
        return _export_obj_split(mesh, output_dir, base, scale, extra_payload=extra_payload,
                                 texture_max_dimension=texture_max_dimension)

    limit = texture_limit(texture_max_dimension)
    mesh = resolve_limited_layers(mesh, limit)
    obj_path = os.path.join(output_dir, f"{base}.obj")
    mtl_path = os.path.join(output_dir, f"{base}.mtl")
    source_mesh = mesh
    if any(tuple(getattr(part, "interchange_transform", ())) not in ((), _identity_matrix())
           and not (part.bone_indices and part.interchange_skin) for part in mesh.submeshes):
        mesh = copy.deepcopy(mesh)
        for part in mesh.submeshes:
            if not (part.bone_indices and part.interchange_skin):
                _bake_interchange_coordinates(part)
        extra_payload = dict(extra_payload or {}, interchange_coordinate_space="world")

    # Write MTL
    portable_sources = {}
    exported_textures = {}
    companions, missing = _write_mtl(mtl_path, mesh.submeshes, source_dir=Path(mesh.path).parent if mesh.path else None,
                                     portable_sources=portable_sources, exported_textures=exported_textures,
                                     max_dimension=limit)
    from .mesh_interchange_materials import interchange_report
    extra_payload = dict(extra_payload or {}, interchange_report=interchange_report(mesh, "obj", missing=missing))
    extra_payload["interchange_texture_sources"] = portable_sources
    # The MTL names the portable copy, not the source texture the companion records;
    # the OBJ return compares against both so an untouched map_Kd is not a change.
    extra_payload["exported_material_textures"] = {
        **dict(extra_payload.get("exported_material_textures") or {}), **exported_textures}

    sidecar_path = _obj_roundtrip_sidecar_path(obj_path)
    native_kwargs = {} if extra_payload is None else {"extra_payload": extra_payload}
    native_exported = _export_obj_native(mesh, obj_path, mtl_path, base, scale, manifest_path=sidecar_path, **native_kwargs)
    if native_exported:
        if not sidecar_path.is_file() or mesh is not source_mesh:
            sidecar_path = write_roundtrip_manifest(source_mesh, obj_path, companion_path=mtl_path, extra_payload=extra_payload)
        logger.info("Exported OBJ: %s (%d verts, %d faces)", obj_path,
                    mesh.total_vertices, mesh.total_faces)
        return list(dict.fromkeys([obj_path, mtl_path, str(sidecar_path), *companions]))
    if not _allow_python_export_fallback(mesh, "export.obj"):
        raise RuntimeError("native OBJ export failed and Python export fallback was blocked")

    # Write OBJ
    lines = [
        f"# Crimson Desert Mesh — {base}",
        f"# {len(mesh.submeshes)} submesh(es), {mesh.total_vertices} verts, {mesh.total_faces} faces",
        "# Exported by Crimson Desert Mod Workbench",
        f"# source_path: {mesh.path}",
        f"# source_format: {mesh.format}",
        f"mtllib {os.path.basename(mtl_path)}",
        "",
    ]

    vert_offset = 1  # OBJ is 1-based
    uv_offset = 1
    normal_offset = 1

    for sm in mesh.submeshes:
        mat = sm.material or sm.name
        lines.append(f"o {sm.name}")
        lines.append(f"usemtl {mat}")

        for x, y, z in sm.vertices:
            lines.append(
                f"v {float(x * scale):.17g} {float(y * scale):.17g} {float(z * scale):.17g}"
            )

        for u, v in sm.uvs:
            lines.append(f"vt {float(u):.17g} {float(1.0 - v):.17g}")

        for nx, ny, nz in sm.normals:
            lines.append(f"vn {float(nx):.17g} {float(ny):.17g} {float(nz):.17g}")

        lines.append("s 1")

        has_uv = bool(sm.uvs)
        has_normals = bool(sm.normals)

        for a, b, c in sm.faces:
            va, vb, vc = a + vert_offset, b + vert_offset, c + vert_offset
            if has_uv and has_normals:
                ta, tb, tc = a + uv_offset, b + uv_offset, c + uv_offset
                na, nb, nc = a + normal_offset, b + normal_offset, c + normal_offset
                lines.append(f"f {va}/{ta}/{na} {vb}/{tb}/{nb} {vc}/{tc}/{nc}")
            elif has_uv:
                ta, tb, tc = a + uv_offset, b + uv_offset, c + uv_offset
                lines.append(f"f {va}/{ta} {vb}/{tb} {vc}/{tc}")
            elif has_normals:
                na, nb, nc = a + normal_offset, b + normal_offset, c + normal_offset
                lines.append(f"f {va}//{na} {vb}//{nb} {vc}//{nc}")
            else:
                lines.append(f"f {va} {vb} {vc}")

        lines.append("")
        vert_offset += len(sm.vertices)
        uv_offset += len(sm.uvs)
        normal_offset += len(sm.normals)

    atomic_write_text(obj_path, "\n".join(lines))

    sidecar_path = write_roundtrip_manifest(source_mesh, obj_path, companion_path=mtl_path, extra_payload=extra_payload)

    logger.info("Exported OBJ: %s (%d verts, %d faces)", obj_path,
                mesh.total_vertices, mesh.total_faces)
    return list(dict.fromkeys([obj_path, mtl_path, str(sidecar_path), *companions]))


def _export_obj_split(mesh, output_dir, base, scale, *, extra_payload=None, texture_max_dimension=0):
    """Export each submesh as a separate OBJ file."""
    results = []
    for i, sm in enumerate(mesh.submeshes):
        sub_name = f"{base}_mesh{i:02d}"
        sub_mesh = copy.copy(mesh)
        sub_mesh.submeshes, sub_mesh.lod_levels = [sm], []
        sub_mesh.total_vertices, sub_mesh.total_faces = len(sm.vertices), len(sm.faces)
        sub_mesh.has_uvs, sub_mesh.has_bones = bool(sm.uvs), bool(sm.bone_indices)
        sub_mesh._cdmw_mesh_asset_lods = []
        asset_lods = getattr(mesh, "_cdmw_mesh_asset_lods", ()) or ()
        for lod_index, parts in enumerate(mesh.lod_levels or [mesh.submeshes]):
            if lod_index >= len(asset_lods) or not any(part is sm for part in parts):
                continue
            asset_lod = asset_lods[lod_index]
            asset_parts = _metadata_value(asset_lod, "submeshes", ()) or ()
            part_index = next(index for index, part in enumerate(parts) if part is sm)
            if part_index < len(asset_parts):
                selected = {key: _metadata_value(asset_lod, key) for key in
                            ("name", "bounds", "metadata", "original_section_offset", "original_section_size")}
                selected["submeshes"] = [asset_parts[part_index]]
                sub_mesh._cdmw_mesh_asset_lods = [selected]
            break
        results.extend(export_obj(sub_mesh, output_dir, sub_name, scale=scale, extra_payload=extra_payload,
                                  texture_max_dimension=texture_max_dimension))
    return results


def _format_mtl_texture_reference(texture_name: str) -> str:
    """Make material-library texture references friendly to OBJ/MTL readers."""
    normalized = str(texture_name or "").strip().replace("\\", "/")
    if not normalized:
        return ""
    if PurePath(normalized).suffix:
        return normalized
    return f"{normalized}.dds"


def _write_mtl(path, submeshes, *, source_dir=None, portable_sources=None, exported_textures=None, max_dimension=0):
    """Write a Wavefront MTL material file.

    ``exported_textures`` receives material name -> the map_Kd reference written.
    """
    from .mesh_interchange_materials import prepare_interchange_material
    seen = set()
    companions, missing = [], []
    lines = ["# Crimson Desert Materials", ""]
    for sm in submeshes:
        n = sm.material or sm.name
        if n in seen:
            continue
        seen.add(n)
        material, files, absent = prepare_interchange_material(sm, Path(path).parent, source_dir,
                                                               max_dimension=max_dimension)
        if portable_sources is not None:
            from .mesh_interchange_materials import portable_texture_sources
            portable_sources.update(portable_texture_sources(material))
        material, derived_files = prepare_legacy_material(material, Path(path).parent)
        files.extend(derived_files)
        companions.extend(files)
        missing.extend(absent)
        pbr = material.get("pbrMetallicRoughness", {})
        rgba = list(pbr.get("baseColorFactor", (0.8, 0.8, 0.8, 1.0)))
        roughness = max(0.0, min(1.0, float(pbr.get("roughnessFactor", 0.5))))
        metallic = max(0.0, min(1.0, float(pbr.get("metallicFactor", 0.0))))
        strength = float(material.get("extensions", {}).get("KHR_materials_emissive_strength", {}).get("emissiveStrength", 1.0))
        emission = [float(v) * strength for v in material.get("emissiveFactor", (0.0, 0.0, 0.0))]
        lines.extend([
            f"newmtl {n}",
            "Ka 1.000 1.000 1.000",
            "Kd " + " ".join(f"{float(v):.9g}" for v in rgba[:3]),
            "Ks 0.100 0.100 0.100",
            f"Ns {min(1000.0, max(0.0, 2.0 / max(roughness * roughness, 0.002) - 2.0)):.9g}",
            f"Pr {roughness:.9g}",
            f"Pm {metallic:.9g}",
            "Ke " + " ".join(f"{v:.9g}" for v in emission),
            f"d {float(rgba[3] if len(rgba) > 3 else 1.0):.9g}",
            "illum 2",
        ])
        for key, command in (("baseColorTexture", "map_Kd"), ("normalTexture", "map_Bump"), ("emissiveTexture", "map_Ke"),
                             ("roughnessTexture", "map_Pr"), ("metallicTexture", "map_Pm"), ("opacityTexture", "map_d")):
            info = material.get("textures", {}).get(key, {})
            reference = _format_mtl_texture_reference(info.get("path", ""))
            if reference and not info.get("missing"):
                option = f"-bm {float(info.get('scale', 1.0)):.9g} " if key == "normalTexture" else ""
                lines.append(f"{command} {option}{reference}")
                if command == "map_Kd" and exported_textures is not None:
                    exported_textures[n] = reference
        lines.append("")

    atomic_write_text(path, "\n".join(lines))
    return companions, missing


# ═══════════════════════════════════════════════════════════════════════
#  FBX BINARY 7.4 EXPORTER
# ═══════════════════════════════════════════════════════════════════════

class _FbxId:
    """Wrapper for FBX unique IDs (always int64)."""
    def __init__(self, val): self.val = val


class _FbxBinaryArray:
    def __init__(self, descriptor: dict, kind: str):
        self.path = Path(str(descriptor.get("path") or ""))
        self.count = int(descriptor.get("count", 0) or 0)
        self.kind = kind

    def __bool__(self) -> bool:
        return self.count > 0

    @property
    def item_size(self) -> int:
        return 8 if self.kind == "d" else 4


class _NativeFbxGeometry:
    def __init__(self, temp_dir: tempfile.TemporaryDirectory, report: dict):
        self._temp_dir = temp_dir
        self._by_index: dict[int, dict[str, _FbxBinaryArray]] = {}
        for raw_item in report.get("submeshes") or ():
            if not isinstance(raw_item, dict):
                continue
            try:
                index = int(raw_item.get("index", len(self._by_index)))
                item = {
                    "vertices": _FbxBinaryArray(raw_item["vertices_binary"], "d"),
                    "indices": _FbxBinaryArray(raw_item["indices_binary"], "i"),
                    "normals": _FbxBinaryArray(raw_item["normals_binary"], "d"),
                    "uvs": _FbxBinaryArray(raw_item["uvs_binary"], "d"),
                }
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            self._by_index[index] = item

    def __bool__(self) -> bool:
        return bool(self._by_index)

    def item(self, index: int) -> dict[str, _FbxBinaryArray] | None:
        return self._by_index.get(index)

    def close(self) -> None:
        self._temp_dir.cleanup()


def _fbx_geometry_native(
    mesh: ParsedMesh,
    *,
    scale: float,
    require_vertex_aligned_uvs: bool = False,
) -> _NativeFbxGeometry | None:
    try:
        from .mesh_native_core import build_native_fbx_geometry_arrays
    except Exception:
        return None
    temp_dir = tempfile.TemporaryDirectory(prefix="cdmw_fbx_geometry_")
    report = build_native_fbx_geometry_arrays(
        mesh,
        temp_dir.name,
        scale=scale,
        require_vertex_aligned_uvs=require_vertex_aligned_uvs,
    )
    if not isinstance(report, dict):
        temp_dir.cleanup()
        return None
    native_geometry = _NativeFbxGeometry(temp_dir, report)
    if not native_geometry:
        native_geometry.close()
        return None
    return native_geometry


def _fbx_prop(v):
    """Encode a single FBX property value."""
    if isinstance(v, bool):
        return b"C" + struct.pack("B", int(v))
    if isinstance(v, _FbxId):
        return b"L" + struct.pack("<q", v.val)
    if isinstance(v, int):
        if -2147483648 <= v <= 2147483647:
            return b"I" + struct.pack("<i", v)
        return b"L" + struct.pack("<q", v)
    if isinstance(v, float):
        return b"D" + struct.pack("<d", v)
    if isinstance(v, str):
        e = v.encode("utf-8")
        return b"S" + struct.pack("<I", len(e)) + e
    if isinstance(v, bytes):
        return b"R" + struct.pack("<I", len(v)) + v
    if isinstance(v, _FbxBinaryArray):
        raw = v.path.read_bytes()
        expected_size = v.count * v.item_size
        if len(raw) != expected_size:
            raise ValueError("invalid native FBX array payload size")
        cmp = zlib.compress(raw)
        enc = 1 if len(cmp) < len(raw) else 0
        payload = cmp if enc else raw
        return v.kind.encode("ascii") + struct.pack("<III", v.count, enc, len(payload)) + payload
    if isinstance(v, list):
        if not v:
            return b"i" + struct.pack("<III", 0, 0, 0)
        if isinstance(v[0], float):
            raw = struct.pack(f"<{len(v)}d", *v)
            cmp = zlib.compress(raw)
            enc = 1 if len(cmp) < len(raw) else 0
            cl = len(cmp) if enc else len(raw)
            return b"d" + struct.pack("<III", len(v), enc, cl) + (cmp if enc else raw)
        raw = struct.pack(f"<{len(v)}i", *v)
        cmp = zlib.compress(raw)
        enc = 1 if len(cmp) < len(raw) else 0
        cl = len(cmp) if enc else len(raw)
        return b"i" + struct.pack("<III", len(v), enc, cl) + (cmp if enc else raw)
    raise TypeError(f"Unsupported FBX property type: {type(v)}")


def _fbx_node(buf: io.BytesIO, name: str, props=None, children=None):
    """Write an FBX binary node with correct absolute end offsets.

    Uses placeholder + patch approach: writes a placeholder end_offset,
    then patches it after all children are written to the same buffer.
    """
    nb = name.encode("ascii")
    props = props or []
    children = children or []

    # Serialize properties
    pb = io.BytesIO()
    for p in props:
        pb.write(_fbx_prop(p))
    pb = pb.getvalue()

    # Write node header with placeholder end_offset
    end_pos_loc = buf.tell()  # remember where end_offset is stored
    buf.write(struct.pack("<I", 0))  # placeholder — patched below
    buf.write(struct.pack("<I", len(props)))
    buf.write(struct.pack("<I", len(pb)))
    buf.write(struct.pack("B", len(nb)))
    buf.write(nb)
    buf.write(pb)

    # Write children directly to the SAME buffer (so offsets are absolute)
    for child_fn in children:
        child_fn(buf)
    if children:
        buf.write(b"\x00" * 13)  # null terminator node

    # Patch the end_offset with the actual current position
    end_offset = buf.tell()
    buf.seek(end_pos_loc)
    buf.write(struct.pack("<I", end_offset))
    buf.seek(end_offset)  # restore position


def _fbx_texture_objects(buf, submesh, texture_id, video_id, info=None):
    if not texture_id:
        return
    info = info or {"path": submesh.texture}
    path = str(info["path"]).replace("\\", "/")
    name = f"{submesh.material or submesh.name}_{info.get('semantic', 'base')}"

    def video(out):
        _fbx_node(out, "Type", ["Clip"])
        _fbx_node(out, "Filename", [path])
        _fbx_node(out, "RelativeFilename", [path])

    def texture(out):
        _fbx_node(out, "Type", ["TextureVideoClip"])
        _fbx_node(out, "Version", [202])
        _fbx_node(out, "TextureName", [f"{name}\x00\x01Texture"])
        _fbx_node(out, "Media", [f"{name}\x00\x01Video"])
        _fbx_node(out, "FileName", [path])
        _fbx_node(out, "RelativeFilename", [path])
        _fbx_node(out, "ModelUVTranslation", [0.0, 0.0])
        _fbx_node(out, "ModelUVScaling", [1.0, 1.0])
        _fbx_node(out, "Texture_Alpha_Source", ["None"])
        _fbx_node(out, "Cropping", [0, 0, 0, 0])
        _fbx_node(out, "Properties70", children=[lambda out: _fbx_node(
            out, "P", ["UVSet", "KString", "", "", "UVMap" + (str(info.get("texCoord")) if info.get("texCoord", 0) else "")])])

    _fbx_node(buf, "Video", [video_id, f"{name}\x00\x01Video", "Clip"], children=[video])
    _fbx_node(buf, "Texture", [texture_id, f"{name}\x00\x01Texture", ""], children=[texture])


_FBX_TEXTURE_LINKS = {"baseColorTexture": "DiffuseColor", "normalTexture": "NormalMap",
                      "metallicTexture": "ReflectionFactor", "roughnessTexture": "ShininessExponent",
                      "emissiveTexture": "EmissiveColor", "opacityTexture": "TransparencyFactor"}


def _prepare_fbx_mesh(mesh, output_dir, *, max_dimension=0):
    prepared = copy.deepcopy(mesh)
    prepared._cdmw_interchange_texture_sources = {}
    missing = []
    for part in prepared.submeshes:
        if not part.bone_indices:
            _bake_interchange_coordinates(part)
        part.interchange_material, _, absent = prepare_interchange_material(
            part, Path(output_dir), Path(mesh.path).parent if mesh.path else None, max_dimension=max_dimension)
        from .mesh_interchange_materials import portable_texture_sources
        prepared._cdmw_interchange_texture_sources.update(portable_texture_sources(part.interchange_material))
        part.interchange_material, _ = prepare_legacy_material(part.interchange_material, Path(output_dir))
        missing.extend(absent)
        part.texture = part.interchange_material.get("textures", {}).get("baseColorTexture", {}).get("path", "")
        if part.uvs:
            part.uv_sets[0] = list(part.uvs)
    return prepared, missing


def _fbx_texture_ids(mesh, uid):
    return [[(info, uid(), uid()) for info in material_fbx_payload(part.interchange_material)["textures"]
             if info["semantic"] in _FBX_TEXTURE_LINKS] for part in mesh.submeshes]


def _fbx_material_properties(buf, part):
    values = material_fbx_payload(part.interchange_material)
    for key, value in (("DiffuseColor", values["diffuse_color"]), ("EmissiveColor", values["emissive_color"])):
        _fbx_node(buf, "P", [key, "Color", "", "A", *value])
    for key, value in (("Opacity", values["opacity"]), ("TransparencyFactor", 1.0 - values["opacity"]),
                       ("ReflectionFactor", values["metallic"]), ("Shininess", 100.0 * (1.0 - values["roughness"]) ** 2),
                       ("EmissiveFactor", values["emissive_factor"]), ("BumpFactor", values["normal_strength"])):
        _fbx_node(buf, "P", [key, "double", "Number", "A", float(value)])


def _fbx_extra_geometry(buf, part):
    uv_sets = dict(part.uv_sets)
    identity_index = max(uv_sets, default=0) + 1
    uv_sets[identity_index] = [(float(i), 1.0) for i in range(len(part.vertices))]
    for index, rows in sorted(uv_sets.items()):
        if index == 0:
            continue
        if len(rows) != len(part.vertices):
            raise ValueError("FBX additional UV count differs from vertex count.")
        def layer(out, rows=rows, index=index):
            for key, value in (("Version", 101), ("Name", "CDMW_VERTEX_ID" if index == identity_index else f"UVMap{index}"),
                               ("MappingInformationType", "ByVertice"), ("ReferenceInformationType", "Direct")):
                _fbx_node(out, key, [value])
            _fbx_node(out, "UV", [[float(v) for u, t in rows for v in (u, 1.0 - t)]])
        _fbx_node(buf, "LayerElementUV", [index], children=[layer])
        def reference(out, index=index):
            _fbx_node(out, "Version", [100])
            def element(out):
                _fbx_node(out, "Type", ["LayerElementUV"])
                _fbx_node(out, "TypedIndex", [index])
            _fbx_node(out, "LayerElement", children=[element])
        _fbx_node(buf, "Layer", [index], children=[reference])
    if part.vertex_colors:
        if len(part.vertex_colors) != len(part.vertices):
            raise ValueError("FBX color count differs from vertex count.")
        def colors(out):
            for key, value in (("Version", 101), ("Name", "Color"), ("MappingInformationType", "ByVertice"),
                               ("ReferenceInformationType", "Direct")):
                _fbx_node(out, key, [value])
            # Blender's FBX reader expects sRGB RGB values; alpha stays linear.
            _fbx_node(out, "Colors", [[
                      c if axis == 3 else (
                          12.92 * c if c <= 0.0031308 else 1.055 * c ** (1.0 / 2.4) - 0.055
                      )
                      for row in part.vertex_colors
                      for axis, v in enumerate(row)
                      for c in (max(0.0, min(1.0, float(v))),)]])
        _fbx_node(buf, "LayerElementColor", [0], children=[colors])


def _write_fbx_manifest(source_mesh, fbx_path, missing, skeleton=None, bone_palette=None, *, prepared_mesh=None):
    from .mesh_glb_interchange import _joint_slots, _source_slot_skins
    payload = {"interchange_report": interchange_report(source_mesh, "fbx", missing=missing, resolved_skeleton=bool(skeleton)),
               "interchange_joint_slots": _joint_slots(source_mesh, skeleton, bone_palette)}
    if skeleton is not None:
        payload["interchange_rig_pose"] = (
            "bind" if getattr(source_mesh, "_cdmw_neutral_appearance", None) is None else "displayed")
    payload["interchange_texture_sources"] = getattr(prepared_mesh, "_cdmw_interchange_texture_sources", {})
    payload["interchange_source_skins"] = _source_slot_skins(source_mesh, skeleton, bone_palette)
    for skin in payload["interchange_source_skins"]:
        matrices = skin.get("inverse_bind_matrices", [])
        if any(any(abs(sum(matrix[axis * 4 + k] ** 2 for k in range(3)) - 1.0) > 1e-4
                   for axis in range(3)) for matrix in matrices):
            payload["interchange_report"]["omitted_from_interchange"].append(
                "bone bind scale/shear normalized for Blender rest bones (exact matrices retained in the CDMW companion)")
            break
    if any(payload["interchange_joint_slots"]):
        payload["allowed_edit_operations"] = [*_OBJ_ROUNDTRIP_ALLOWED_EDIT_OPERATIONS, "replace_skin_weights_same_count"]
    write_roundtrip_manifest(source_mesh, fbx_path, extra_payload=payload)


def _fbx_bone_visual_sizes(skeleton, scale: float = 1.0) -> dict[int, float]:
    """Compute FBX LimbNode Size values from child distances."""
    bones = list(getattr(skeleton, "bones", None) or [])
    if not bones:
        return {}
    abs_scale = abs(float(scale)) if abs(float(scale)) > 1e-8 else 1.0
    children_by_parent: dict[int, list[object]] = {}
    bones_by_index: dict[int, object] = {}
    for bone in bones:
        index = int(getattr(bone, "index", len(bones_by_index)) or 0)
        bones_by_index[index] = bone
        parent_index = int(getattr(bone, "parent_index", -1) or -1)
        if parent_index >= 0:
            children_by_parent.setdefault(parent_index, []).append(bone)

    sizes: dict[int, float] = {}
    for bone in bones:
        index = int(getattr(bone, "index", 0) or 0)
        position = tuple(getattr(bone, "position", ()) or (0.0, 0.0, 0.0))
        if len(position) < 3:
            continue
        distances: list[float] = []
        for child in children_by_parent.get(index, ()):
            child_position = tuple(getattr(child, "position", ()) or (0.0, 0.0, 0.0))
            if len(child_position) < 3:
                continue
            dx = float(child_position[0]) - float(position[0])
            dy = float(child_position[1]) - float(position[1])
            dz = float(child_position[2]) - float(position[2])
            distance = math.sqrt(dx * dx + dy * dy + dz * dz)
            if distance > 1e-4:
                distances.append(distance)
        if distances:
            sizes[index] = max(distances) * abs_scale

    default_leaf_size = 0.02 * abs_scale
    for bone in bones:
        index = int(getattr(bone, "index", 0) or 0)
        if index in sizes:
            continue
        parent_index = int(getattr(bone, "parent_index", -1) or -1)
        if parent_index >= 0 and parent_index in sizes:
            sizes[index] = sizes[parent_index] * 0.5
        else:
            sizes[index] = default_leaf_size

    minimum = 0.005 * abs_scale
    maximum = 2.0 * abs_scale
    return {index: max(minimum, min(float(size), maximum)) for index, size in sizes.items()}


def _export_fbx_native(
    mesh: ParsedMesh,
    fbx_path: str,
    base: str,
    scale: float,
    *,
    skeleton: object = None,
    bone_palette: object = None,
) -> bool:
    try:
        from .mesh_native_core import export_native_fbx
    except Exception:
        return False
    return export_native_fbx(
        mesh,
        fbx_path,
        base_name=base,
        scale=scale,
        skeleton=skeleton,
        bone_palette=bone_palette,
    )


def _allow_python_export_fallback(mesh: ParsedMesh, operation: str) -> bool:
    if os.environ.get("CDMW_DISABLE_NATIVE_MESH_CORE", "").strip():
        return True
    try:
        from .mesh_native_core import native_mesh_core_available, record_native_mesh_core_fallback
    except Exception:
        return True
    if not native_mesh_core_available():
        return True
    vertex_count = _mesh_count_hint(mesh, "total_vertices")
    face_count = _mesh_count_hint(mesh, "total_faces")
    record_native_mesh_core_fallback(
        f"{operation}.blocked",
        "Python export fallback blocked while native mesh core is available",
        vertex_count=vertex_count,
        face_count=face_count,
    )
    return False


def _mesh_count_hint(mesh: ParsedMesh, attr: str) -> int:
    try:
        value = int(getattr(mesh, attr, 0) or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    return value if value >= 0 else 0


def _write_python_fbx_geometry(buf, sm, native_item, scale):
    W = _fbx_node
    if native_item is not None:
        verts_flat = native_item["vertices"]
        indices_flat = native_item["indices"]
        normals_flat = native_item["normals"]
        uvs_flat = native_item["uvs"]
        uv_indices = []
    else:
        verts_flat = []
        for x, y, z in sm.vertices:
            verts_flat.extend([float(x * scale), float(y * scale), float(z * scale)])

        indices_flat = []
        for a, b_idx, c in sm.faces:
            indices_flat.extend([a, b_idx, c ^ -1])  # FBX: last index XOR -1

        normals_flat = []
        for nx, ny, nz in sm.normals:
            normals_flat.extend([float(nx), float(ny), float(nz)])

        uvs_flat = []
        uv_indices = []
        for i_v, (u, v) in enumerate(sm.uvs):
            uvs_flat.extend([float(u), 1.0 - float(v)])
            uv_indices.append(i_v)

    def geom_node(b2, vf=verts_flat, iff=indices_flat, nf=normals_flat,
                  uf=uvs_flat, ui=uv_indices, sm_ref=sm):
        def layer_elem_normal(b3, nf_=nf):
            W(b3, "Version", [101])
            W(b3, "Name", [""])
            W(b3, "MappingInformationType", ["ByVertice"])
            W(b3, "ReferenceInformationType", ["Direct"])
            W(b3, "Normals", [nf_])

        def layer_elem_uv(b3, uf_=uf, ui_=ui):
            W(b3, "Version", [101])
            W(b3, "Name", ["UVMap"])
            W(b3, "MappingInformationType", ["ByVertice"])
            W(b3, "ReferenceInformationType", ["Direct"])
            W(b3, "UV", [uf_])

        def layer0(b3):
            W(b3, "Version", [100])
            if sm_ref.vertex_colors:
                def le_color(b4):
                    W(b4, "Type", ["LayerElementColor"])
                    W(b4, "TypedIndex", [0])
                W(b3, "LayerElement", children=[le_color])

            def le_normal(b4):
                W(b4, "Type", ["LayerElementNormal"])
                W(b4, "TypedIndex", [0])
            W(b3, "LayerElement", children=[le_normal])

            if uf:
                def le_uv(b4):
                    W(b4, "Type", ["LayerElementUV"])
                    W(b4, "TypedIndex", [0])
                W(b3, "LayerElement", children=[le_uv])

        W(b2, "Vertices", [vf])
        W(b2, "PolygonVertexIndex", [iff])

        if nf:
            W(b2, "LayerElementNormal", [0], children=[layer_elem_normal])
        if uf:
            W(b2, "LayerElementUV", [0], children=[layer_elem_uv])
        W(b2, "Layer", [0], children=[layer0])
        _fbx_extra_geometry(b2, sm_ref)

    geom_node(buf)


def export_fbx(mesh: ParsedMesh, output_dir: str, name: str = "",
               scale: float = 1.0, *, texture_max_dimension: int = 0) -> str:
    """Export mesh to binary FBX 7.4 file.

    Compatible with Blender 2.8+, Maya, 3ds Max, Unity 5+, Unreal Engine 4+.
    """
    os.makedirs(output_dir, exist_ok=True)
    skeleton = getattr(mesh, "interchange_skeleton", None)
    palette = getattr(mesh, "interchange_bone_palette", None)
    if skeleton is None:
        from .mesh_glb_assets import authored_fbx_skeleton
        skeleton, palette = authored_fbx_skeleton(mesh)
    if skeleton is not None:
        return export_fbx_with_skeleton(mesh, skeleton, output_dir, name, scale,
                                        bone_palette=palette, texture_max_dimension=texture_max_dimension)
    base = name or Path(mesh.path).stem
    fbx_path = os.path.join(output_dir, f"{base}.fbx")
    limit = texture_limit(texture_max_dimension)
    source_mesh = resolve_limited_layers(mesh, limit)
    mesh, missing = _prepare_fbx_mesh(source_mesh, output_dir, max_dimension=limit)

    if _export_fbx_native(mesh, fbx_path, base, scale):
        _write_fbx_manifest(source_mesh, fbx_path, missing, prepared_mesh=mesh)
        logger.info("Exported FBX: %s (%d verts, %d faces)", fbx_path,
                    mesh.total_vertices, mesh.total_faces)
        return fbx_path
    native_geometry = _fbx_geometry_native(mesh, scale=scale)
    if native_geometry is None and not _allow_python_export_fallback(mesh, "export.fbx"):
        raise RuntimeError("native FBX export failed and Python export fallback was blocked")

    buf = io.BytesIO()
    W = _fbx_node

    # Header
    buf.write(b"Kaydara FBX Binary  \x00")
    buf.write(b"\x1a\x00")
    buf.write(struct.pack("<I", 7400))  # version

    id_ctr = [3_000_000_000]

    def uid():
        id_ctr[0] += 1
        return _FbxId(id_ctr[0])

    now = datetime.now()
    ts = now.strftime("%Y-%m-%d %H:%M:%S")

    # FBXHeaderExtension
    def header_ext(b):
        W(b, "FBXHeaderVersion", [1003])
        W(b, "FBXVersion", [7400])
        W(b, "Creator", ["Crimson Desert Mod Workbench Mesh Exporter"])

    W(buf, "FBXHeaderExtension", children=[header_ext])

    # GlobalSettings
    def global_settings(b):
        def props70(b2):
            W(b2, "P", ["UpAxis", "int", "Integer", "", 1])
            W(b2, "P", ["UpAxisSign", "int", "Integer", "", 1])
            W(b2, "P", ["FrontAxis", "int", "Integer", "", 2])
            W(b2, "P", ["FrontAxisSign", "int", "Integer", "", 1])
            W(b2, "P", ["CoordAxis", "int", "Integer", "", 0])
            W(b2, "P", ["CoordAxisSign", "int", "Integer", "", 1])
            # One game unit is a metre, and UnitScaleFactor states how many centimetres
            # a unit is; an importer divides by it. Declaring 1 claimed centimetres and
            # shrank every export a hundredfold. Mirrors the native writer.
            W(b2, "P", ["UnitScaleFactor", "double", "Number", "", 100.0])
            W(b2, "P", ["OriginalUnitScaleFactor", "double", "Number", "", 100.0])
        W(b, "Properties70", children=[props70])
    W(buf, "GlobalSettings", children=[global_settings])

    # Build mesh/model/material IDs
    mesh_ids = []
    model_ids = []
    mat_ids = []
    for sm in mesh.submeshes:
        mesh_ids.append(uid())
        model_ids.append(uid())
        mat_ids.append(uid())
    texture_ids = _fbx_texture_ids(mesh, uid)

    root_id = uid()
    # Objects
    def objects(b):
        for idx, sm in enumerate(mesh.submeshes):
            mid = mesh_ids[idx]
            mod_id = model_ids[idx]
            ma_id = mat_ids[idx]

            # Geometry node
            native_item = native_geometry.item(idx) if native_geometry is not None else None
            def geom_node(out, part=sm, item=native_item):
                _write_python_fbx_geometry(out, part, item, scale)

            W(b, "Geometry", [mid, f"{sm.name}\x00\x01Geometry", "Mesh"],
              children=[geom_node])

            # Model node
            def model_node(b2):
                W(b2, "Version", [232])

                def props(b3):
                    W(b3, "P", ["Lcl Translation", "Lcl Translation", "", "A", 0.0, 0.0, 0.0])
                    W(b3, "P", ["Lcl Rotation", "Lcl Rotation", "", "A", 0.0, 0.0, 0.0])
                    W(b3, "P", ["Lcl Scaling", "Lcl Scaling", "", "A", 1.0, 1.0, 1.0])
                W(b2, "Properties70", children=[props])

            W(b, "Model", [mod_id, f"{sm.name}\x00\x01Model", "Mesh"],
              children=[model_node])

            # Material node
            def mat_node(b2):
                W(b2, "Version", [102])
                W(b2, "ShadingModel", ["phong"])

                def mat_props(b3):
                    _fbx_material_properties(b3, sm)
                W(b2, "Properties70", children=[mat_props])

            W(b, "Material", [ma_id, f"{sm.material or sm.name}\x00\x01Material", ""],
              children=[mat_node])
            for info, texture_id, video_id in texture_ids[idx]:
                _fbx_texture_objects(b, sm, texture_id, video_id, info)

    try:
        W(buf, "Objects", children=[objects])
    finally:
        if native_geometry is not None:
            native_geometry.close()

    # Connections
    def connections(b):
        for idx in range(len(mesh.submeshes)):
            # Model → Root
            W(b, "C", ["OO", model_ids[idx], _FbxId(0)])
            # Geometry → Model
            W(b, "C", ["OO", mesh_ids[idx], model_ids[idx]])
            # Material → Model
            W(b, "C", ["OO", mat_ids[idx], model_ids[idx]])
            for info, texture_id, video_id in texture_ids[idx]:
                W(b, "C", ["OP", texture_id, mat_ids[idx], _FBX_TEXTURE_LINKS[info["semantic"]]])
                W(b, "C", ["OO", video_id, texture_id])

    W(buf, "Connections", children=[connections])

    # Footer
    buf.write(b"\x00" * 13)  # null terminator

    # FBX footer
    buf.write(b"\xfa\xbc\xab\x09\xd0\xc8\xd4\x66\xb1\x76\xfb\x83\x1c\xf7\x26\x7e")  # padding
    buf.write(b"\x00" * 4)
    buf.write(struct.pack("<I", 7400))
    buf.write(b"\x00" * 120)
    buf.write(bytes([
        0xf8, 0x5a, 0x8c, 0x6a, 0xde, 0xf5, 0xd9, 0x7e,
        0xec, 0xe9, 0x0c, 0xe3, 0x75, 0x8f, 0x29, 0x0b,
    ]))

    atomic_write_bytes(fbx_path, buf.getvalue())
    _write_fbx_manifest(source_mesh, fbx_path, missing, prepared_mesh=mesh)

    logger.info("Exported FBX: %s (%d verts, %d faces)", fbx_path,
                mesh.total_vertices, mesh.total_faces)
    return fbx_path


def export_fbx_with_skeleton(mesh: ParsedMesh, skeleton, output_dir: str,
                              name: str = "", scale: float = 1.0,
                              bone_palette: object = None, *, texture_max_dimension: int = 0) -> str:
    """Export mesh + skeleton to FBX with an armature and skin binding.

    The skeleton parameter is a Skeleton object from skeleton_parser. Bone
    hierarchy is written as FBX LimbNode models, and the native writer binds the
    mesh to it with Skin and Cluster deformers carrying per-vertex indexes and
    weights. Compatible with Blender, Maya, Unity, Unreal.

    ``bone_palette`` maps a PAC's influence slots onto this skeleton's bone
    indices -- pass the result of ``resolve_pac_bone_palette``. ``None`` means
    the slots already are bone indices, which is only right for a mesh that
    stores them that way; an empty sequence means a palette was wanted and did
    not resolve. A rigidly bound mesh is that second case, and is written as
    geometry plus armature with no binding, which is the honest result: nothing
    in the file says which bone it follows.

    Skinned export requires the native mesh core. The Python fallback remains
    available for an unskinned mesh and its optional armature.
    """
    from .mesh_neutral_appearance import rest_skeleton

    # The armature rests in the shape the mesh is written in, which is the
    # displayed pose when the mesh carries the appearance it is displayed with.
    skeleton, _rig_pose = rest_skeleton(mesh, skeleton)
    os.makedirs(output_dir, exist_ok=True)
    base = name or Path(mesh.path).stem
    fbx_path = os.path.join(output_dir, f"{base}.fbx")
    limit = texture_limit(texture_max_dimension)
    source_mesh = resolve_limited_layers(mesh, limit)
    mesh, missing = _prepare_fbx_mesh(source_mesh, output_dir, max_dimension=limit)

    if _export_fbx_native(mesh, fbx_path, base, scale, skeleton=skeleton, bone_palette=bone_palette):
        _write_fbx_manifest(source_mesh, fbx_path, missing, skeleton, bone_palette, prepared_mesh=mesh)
        bone_count = len(skeleton.bones) if skeleton else 0
        logger.info("Exported FBX+Skeleton: %s (%d verts, %d faces, %d bones)",
                    fbx_path, mesh.total_vertices, mesh.total_faces, bone_count)
        return fbx_path
    if skeleton and (bone_palette is None or bone_palette) and any(
        part.bone_indices and part.bone_weights for part in mesh.submeshes
    ):
        raise RuntimeError("Native mesh core is required for skinned FBX export; refusing to drop skin binding.")
    native_geometry = _fbx_geometry_native(mesh, scale=scale, require_vertex_aligned_uvs=True)
    if native_geometry is None and not _allow_python_export_fallback(mesh, "export.fbx_skeleton"):
        raise RuntimeError("native FBX skeleton export failed and Python export fallback was blocked")

    buf = io.BytesIO()
    W = _fbx_node

    # Header
    buf.write(b"Kaydara FBX Binary  \x00")
    buf.write(b"\x1a\x00")
    buf.write(struct.pack("<I", 7400))

    id_ctr = [3_000_000_000]
    def uid():
        id_ctr[0] += 1
        return _FbxId(id_ctr[0])

    # FBXHeaderExtension
    def header_ext(b):
        W(b, "FBXHeaderVersion", [1003])
        W(b, "FBXVersion", [7400])
        W(b, "Creator", ["Crimson Desert Mod Workbench Mesh+Skeleton Exporter"])
    W(buf, "FBXHeaderExtension", children=[header_ext])

    # GlobalSettings
    def global_settings(b):
        def props70(b2):
            W(b2, "P", ["UpAxis", "int", "Integer", "", 1])
            W(b2, "P", ["UpAxisSign", "int", "Integer", "", 1])
            W(b2, "P", ["FrontAxis", "int", "Integer", "", 2])
            W(b2, "P", ["FrontAxisSign", "int", "Integer", "", 1])
            W(b2, "P", ["CoordAxis", "int", "Integer", "", 0])
            W(b2, "P", ["CoordAxisSign", "int", "Integer", "", 1])
            # One game unit is a metre, and UnitScaleFactor states how many centimetres
            # a unit is; an importer divides by it. Declaring 1 claimed centimetres and
            # shrank every export a hundredfold. Mirrors the native writer.
            W(b2, "P", ["UnitScaleFactor", "double", "Number", "", 100.0])
            W(b2, "P", ["OriginalUnitScaleFactor", "double", "Number", "", 100.0])
        W(b, "Properties70", children=[props70])
    W(buf, "GlobalSettings", children=[global_settings])

    # Build IDs
    mesh_ids, model_ids, mat_ids = [], [], []
    for sm in mesh.submeshes:
        mesh_ids.append(uid())
        model_ids.append(uid())
        mat_ids.append(uid())
    texture_ids = _fbx_texture_ids(mesh, uid)

    bone_model_ids = {}
    bone_attr_ids = {}
    if skeleton and skeleton.bones:
        for bone in skeleton.bones:
            bone_model_ids[bone.index] = uid()
            bone_attr_ids[bone.index] = uid()
    bone_visual_sizes = _fbx_bone_visual_sizes(skeleton, scale) if skeleton and skeleton.bones else {}

    root_id = uid()
    skin_id = uid() if skeleton and skeleton.bones else None
    # Objects
    def objects(b):
        # Mesh geometry + model + material (same as before)
        for idx, sm in enumerate(mesh.submeshes):
            mid = mesh_ids[idx]
            mod_id = model_ids[idx]
            ma_id = mat_ids[idx]

            native_item = native_geometry.item(idx) if native_geometry is not None else None
            def geom_node(out, part=sm, item=native_item):
                _write_python_fbx_geometry(out, part, item, scale)

            W(b, "Geometry", [mid, f"{sm.name}\x00\x01Geometry", "Mesh"],
              children=[geom_node])

            def model_node(b2):
                W(b2, "Version", [232])
            W(b, "Model", [mod_id, f"{sm.name}\x00\x01Model", "Mesh"],
              children=[model_node])

            def mat_node(b2):
                W(b2, "Version", [102])
                W(b2, "ShadingModel", ["phong"])
                W(b2, "Properties70", children=[lambda b3: _fbx_material_properties(b3, sm)])
            W(b, "Material", [ma_id, f"{sm.material or sm.name}\x00\x01Material", ""],
              children=[mat_node])
            for info, texture_id, video_id in texture_ids[idx]:
                _fbx_texture_objects(b, sm, texture_id, video_id, info)

        # Bone nodes
        if skeleton and skeleton.bones:
            for bone in skeleton.bones:
                # NodeAttribute (LimbNode)
                def bone_attr(b2, bn=bone):
                    W(b2, "TypeFlags", ["Skeleton"])
                    def props(b3, size=bone_visual_sizes.get(bn.index, 0.02 * abs(float(scale) or 1.0))):
                        W(b3, "P", ["Size", "double", "Number", "", float(size)])
                    W(b2, "Properties70", children=[props])
                W(b, "NodeAttribute", [bone_attr_ids[bone.index],
                    f"{bone.name}\x00\x01NodeAttribute", "LimbNode"],
                    children=[bone_attr])

                # Model for bone
                def bone_model(b2, bn=bone):
                    W(b2, "Version", [232])
                    def props(b3, _bn=bn):
                        W(b3, "P", ["Lcl Translation", "Lcl Translation", "", "A",
                                    float(_bn.position[0] * scale),
                                    float(_bn.position[1] * scale),
                                    float(_bn.position[2] * scale)])
                    W(b2, "Properties70", children=[props])

                W(b, "Model", [bone_model_ids[bone.index],
                    f"{bone.name}\x00\x01Model", "LimbNode"],
                    children=[bone_model])

    try:
        W(buf, "Objects", children=[objects])
    finally:
        if native_geometry is not None:
            native_geometry.close()

    # Connections
    def connections(b):
        for idx in range(len(mesh.submeshes)):
            W(b, "C", ["OO", model_ids[idx], _FbxId(0)])
            W(b, "C", ["OO", mesh_ids[idx], model_ids[idx]])
            W(b, "C", ["OO", mat_ids[idx], model_ids[idx]])

            for info, texture_id, video_id in texture_ids[idx]:
                W(b, "C", ["OP", texture_id, mat_ids[idx], _FBX_TEXTURE_LINKS[info["semantic"]]])
                W(b, "C", ["OO", video_id, texture_id])

        # Bone connections
        if skeleton and skeleton.bones:
            for bone in skeleton.bones:
                # NodeAttribute → Bone Model
                W(b, "C", ["OO", bone_attr_ids[bone.index], bone_model_ids[bone.index]])
                # Bone → Parent (or root)
                if bone.parent_index >= 0 and bone.parent_index in bone_model_ids:
                    W(b, "C", ["OO", bone_model_ids[bone.index],
                               bone_model_ids[bone.parent_index]])
                else:
                    W(b, "C", ["OO", bone_model_ids[bone.index], _FbxId(0)])

    W(buf, "Connections", children=[connections])

    # Footer
    buf.write(b"\x00" * 13)
    buf.write(b"\xfa\xbc\xab\x09\xd0\xc8\xd4\x66\xb1\x76\xfb\x83\x1c\xf7\x26\x7e")
    buf.write(b"\x00" * 4)
    buf.write(struct.pack("<I", 7400))
    buf.write(b"\x00" * 120)
    buf.write(bytes([
        0xf8, 0x5a, 0x8c, 0x6a, 0xde, 0xf5, 0xd9, 0x7e,
        0xec, 0xe9, 0x0c, 0xe3, 0x75, 0x8f, 0x29, 0x0b,
    ]))

    atomic_write_bytes(fbx_path, buf.getvalue())
    _write_fbx_manifest(source_mesh, fbx_path, missing, skeleton, bone_palette, prepared_mesh=mesh)

    bone_count = len(skeleton.bones) if skeleton else 0
    logger.info("Exported FBX+Skeleton: %s (%d verts, %d faces, %d bones)",
                fbx_path, mesh.total_vertices, mesh.total_faces, bone_count)
    return fbx_path
