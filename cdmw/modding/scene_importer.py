"""Scene import for replacement and editable OBJ/FBX/glTF packages."""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import math
import mimetypes
import re
import struct
import tempfile
import threading
import xml.etree.ElementTree as ET
from collections import OrderedDict, defaultdict
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Optional, Sequence
from urllib.parse import unquote, urlparse

from .logging import get_logger
from .mesh_importer import import_obj
from .mesh_parser import ParsedMesh, SubMesh, _compute_smooth_normals, parse_mesh
from cdmw.models import PreviewMaterialParameterInput, PreviewMaterialTextureInput
from cdmw.core.common import raise_if_cancelled
from .scene_geometry_utils import _bbox, _dedupe_text, _safe_int
from .scene_geometry_utils import _copy_submesh_with_transform
from .scene_gltf_import import (
    _GLTF_COMPONENT_FORMATS,
    _GLTF_IMAGE_MIME_EXTENSIONS,
    _GLTF_TYPE_COUNTS,
    _GltfMeshInstance,
    _GltfPayload,
    _apply_gltf_preview_material_metadata,
    _attach_gltf_vertex_color_summary,
    _bake_gltf_skin_primitive,
    _compose_trs_matrix,
    _decode_data_uri,
    _decode_data_uri_with_mime,
    _embedded_gltf_extract_dir,
    _gltf_buffer_view,
    _gltf_inverse_bind_matrices,
    _gltf_mat4_to_row_major,
    _gltf_material_info,
    _gltf_material_texcoord_index,
    _gltf_node_matrix,
    _gltf_node_world_matrices,
    _gltf_scene_material_slot,
    _gltf_skin_joint_matrices,
    _gltf_texture_image_path,
    _gltf_texture_info_parameters,
    _gltf_texture_info_texcoord,
    _gltf_texture_transform,
    _iter_gltf_mesh_instances,
    _load_gltf_payload,
    _normalize_gltf_component,
    _parse_gltf_primitive,
    _read_glb,
    _read_gltf_accessor,
    _read_gltf_buffer_view_bytes,
    _read_gltf_vertex_colors,
    _resolve_gltf_image,
    _validate_gltf_static_payload,
    _walk_gltf_node,
    _write_embedded_gltf_image,
    import_gltf,
)
from .scene_collada_import import (
    _ColladaGeometry,
    _collada_corner_index,
    _collada_image_paths,
    _collada_material_names,
    _collada_material_parameters,
    _collada_material_texture_slots,
    _collada_node_matrix,
    _collada_sources,
    _collada_vertices_sources,
    _guess_scene_material_texture,
    _iter_collada_geometry_instances,
    _parse_collada_geometry,
    _parse_collada_primitive,
    _resolve_collada_image_reference,
    _source_tuple,
    import_dae,
)
from .scene_geometry_utils import _dedupe_paths
from .scene_material_audit import (
    _apply_scene_material_parameters_to_submesh,
    _apply_scene_material_slots_to_submesh,
    _scene_parameter_color,
    _scene_parameter_numeric,
)
from .scene_geometry_utils import (
    _float_list,
    _identity_matrix,
    _invert_affine_matrix,
    _multiply_matrix,
    _normalize_vec,
    _parse_float_list,
    _resolve_scene_uri,
    _transform_point,
    _transform_vector,
)
from .scene_material_audit import (
    ExternalMaterialClassEvidence,
    ExternalMaterialInventory,
    ExternalMaterialSectionInventory,
    ExternalMaterialTextureInventory,
    ExternalModelAudit,
    ImportedMaterialBinding,
    SceneMaterialTextureSlot,
    _MATERIAL_CLASS_TEXTURE_ROLE_TOKENS,
    _SCENE_SLOT_PARAMETER_NAMES,
    _SCENE_TEXTURE_FACT_CHANNEL_STATS_MAX_PIXELS,
    _aggregate_external_material_classes,
    _append_scene_parameter,
    _audit_texture_slot_from_path,
    _build_external_material_inventory,
    _channel_stats_evidence,
    _classify_external_material,
    _external_inventory_alpha_mode,
    _external_inventory_color_factor,
    _external_inventory_emissive_color,
    _external_inventory_scalar_hints,
    _external_inventory_texture_slots,
    _external_inventory_vertex_alpha,
    _external_inventory_vertex_color_factor,
    _external_inventory_warnings,
    _external_inventory_workflow_from_slots,
    _external_material_inventory_from_binding_group,
    _external_material_inventory_from_submesh_group,
    _external_material_section_inventory,
    _external_slot_color_space,
    _external_texture_input_source,
    _external_texture_input_texcoord,
    _external_texture_input_uv_transform,
    _external_texture_inventory_from_input,
    _external_texture_inventory_from_path,
    _hex_color_to_rgb,
    _material_class_texture_token_text,
    _mesh_extent,
    _normalize_external_pbr_workflow,
    _normalized_material_scalar_name,
    _result_with_external_audit,
    _safe_float_or_none,
    _scene_material_slot,
    _scene_preview_color_parameter,
    _scene_preview_float_parameter,
    _scene_preview_string_parameter,
    _scene_slot_semantics,
    _texture_image_facts,
    _texture_resolution,
    _visible_texture_score,
    audit_external_model,
)

logger = get_logger("core.scene_importer")

from .scene_texture_discovery import (
    LOCAL_ARCHIVE_MESH_IMPORT_EXTENSIONS,
    SCENE_COMPANION_SOURCE_EXTENSIONS,
    SCENE_SIDECAR_SOURCE_EXTENSIONS,
    SCENE_TEXTURE_DIAGNOSTIC_ONLY_EXTENSIONS,
    SCENE_TEXTURE_SOURCE_EXTENSIONS,
    _attach_fallback_texture_references,
    _attach_sibling_material_texture_slots,
    _discover_local_mesh_companion_files,
    _discover_local_mesh_sidecars,
    _discover_material_named_texture_files,
    _discover_nearby_scene_texture_files,
    _find_first_local_file_by_basename,
    _local_package_root,
    _local_sidecar_texture_references,
    _nearby_scene_texture_roots,
    _obj_map_reference_from_parts,
    _obj_material_library_paths,
    _obj_material_parameters,
    _obj_material_texture_paths,
    _obj_material_texture_references,
    _obj_material_texture_slots,
    _read_local_sidecar_text,
    _resolve_local_texture_reference,
    _resolve_scene_texture_path_reference,
    _scene_texture_candidate_priority,
    _scene_texture_fallback_slot_kind,
    _scene_texture_group_key,
    _scene_texture_search_roots,
    discover_local_mesh_supplemental_files,
    discover_scene_texture_files,
)

SCENE_IMPORT_EXTENSIONS = {".obj", ".fbx", ".dae", ".gltf", ".glb", ".zip"} | LOCAL_ARCHIVE_MESH_IMPORT_EXTENSIONS


from .scene_import_result_ops import (
    SceneImportResult,
    SceneMeshAppendResult,
    SceneMeshQualityReductionReport,
    _decimate_submesh_for_import_quality,
    _scene_result_context,
    append_scene_import_to_mesh,
    flatten_scene_import_result_parts,
    group_scene_import_result_parts_by_material,
    reduce_scene_import_result_quality,
    refresh_parsed_mesh_totals,
)
from .scene_import_uv import ensure_external_scene_uvs


def import_scene_mesh(path: str | Path, *, selected_member: str = "", preserve_authoring: bool = False, blender_path: str = "") -> ParsedMesh:
    return import_scene_mesh_with_report(path, selected_member=selected_member, preserve_authoring=preserve_authoring, blender_path=blender_path).mesh


def _attach_loose_character_presentation(
    source_path: Path,
    mesh: ParsedMesh,
    source_data: bytes,
    diagnostics: list[str],
    stop_event: Optional[threading.Event],
) -> None:
    if source_path.suffix.casefold() != ".pac":
        return
    from cdmw.core.archive_mesh_appearance import apply_loose_character_appearance_for_preview

    presentation_mesh, appearance_notes = apply_loose_character_appearance_for_preview(
        source_path, mesh, source_data, stop_event=stop_event
    )
    if presentation_mesh is not mesh:
        setattr(mesh, "_cdmw_presentation_mesh", presentation_mesh)
    diagnostics.extend(appearance_notes)


def import_scene_mesh_with_report(
    path: str | Path,
    *,
    include_external_audit: bool = True,
    tolerate_missing_texture_files: bool = False,
    selected_member: str = "",
    stop_event: Optional[threading.Event] = None,
    preserve_authoring: bool = False,
    preserve_skinning: bool = False,
    attach_roundtrip_sidecar: bool = True,
    blender_path: str = "",
) -> SceneImportResult:
    raise_if_cancelled(stop_event, "Scene import cancelled.")
    source_path = Path(path).expanduser().resolve()
    suffix = source_path.suffix.lower()
    if suffix == ".zip":
        return _import_zip_result(source_path, selected_member=selected_member,
                                  include_external_audit=include_external_audit,
                                  tolerate_missing_texture_files=tolerate_missing_texture_files,
                                  stop_event=stop_event, preserve_authoring=preserve_authoring,
                                  preserve_skinning=preserve_skinning,
                                  attach_roundtrip_sidecar=attach_roundtrip_sidecar,
                                  blender_path=blender_path)
    if suffix == ".obj":
        mesh = import_obj(str(source_path))
        raise_if_cancelled(stop_event, "Scene import cancelled.")
        if not str(getattr(mesh, "format", "") or "").strip():
            mesh.format = "obj"
        if not str(getattr(mesh, "path", "") or "").strip():
            mesh.path = source_path.as_posix()
        material_slots = _obj_material_texture_slots(source_path)
        material_parameters = _obj_material_parameters(source_path)
        material_slots_by_lower = {str(name or "").strip().lower(): slots for name, slots in material_slots.items()}
        material_parameters_by_lower = {str(name or "").strip().lower(): parameters for name, parameters in material_parameters.items()}
        for submesh in tuple(getattr(mesh, "submeshes", ()) or ()):
            material_key = str(getattr(submesh, "material", "") or "").strip()
            slots = material_slots.get(material_key) or material_slots_by_lower.get(material_key.lower()) or ()
            parameters = material_parameters.get(material_key) or material_parameters_by_lower.get(material_key.lower()) or ()
            if slots or parameters:
                _apply_scene_material_slots_to_submesh(submesh, slots, material_parameters=parameters, confidence="obj_mtl")
        discovered_textures = discover_scene_texture_files(source_path, mesh)
        raise_if_cancelled(stop_event, "Scene import cancelled.")
        _attach_fallback_texture_references(mesh, discovered_textures)
        attached_slots = _attach_sibling_material_texture_slots(mesh, discovered_textures)
        diagnostics = (
            (f"Attached {attached_slots:,} sibling OBJ texture support slot(s) by filename fallback.",)
            if attached_slots
            else ()
        )
        return ensure_external_scene_uvs(
            _result_with_external_audit(
                source_path,
                SceneImportResult(mesh=mesh, diagnostics=diagnostics, discovered_texture_files=discovered_textures),
                enabled=include_external_audit,
            ),
            source_path,
            stop_event=stop_event,
        )
    if suffix == ".dae":
        from .scene_material_audit import ImportedMaterialBinding

        mesh = import_dae(source_path)
        raise_if_cancelled(stop_event, "Scene import cancelled.")
        discovered_textures = discover_scene_texture_files(source_path, mesh)
        raise_if_cancelled(stop_event, "Scene import cancelled.")
        attached_slots = _attach_sibling_material_texture_slots(mesh, discovered_textures)
        dae_bindings: list[ImportedMaterialBinding] = []
        for sm_index, submesh in enumerate(getattr(mesh, "submeshes", ()) or ()):
            mat_name = str(getattr(submesh, "material", "") or getattr(submesh, "name", "") or "").strip()
            slot_pairs: list[tuple[str, Path]] = []
            seen_slots: set[tuple[str, str]] = set()
            for role, tex_path in tuple(getattr(submesh, "texture_slots", ()) or ()):
                text_path = str(tex_path or "").strip()
                if role and text_path and (role, text_path) not in seen_slots:
                    seen_slots.add((role, text_path))
                    slot_pairs.append((str(role), Path(text_path)))
            for tex_in in tuple(getattr(submesh, "preview_material_texture_inputs", ()) or ()):
                role = str(getattr(tex_in, "slot_kind", "") or "").strip()
                text_path = str(getattr(tex_in, "source_texture_path", "") or getattr(tex_in, "preview_texture_path", "") or "").strip()
                if role and text_path and (role, text_path) not in seen_slots:
                    seen_slots.add((role, text_path))
                    slot_pairs.append((role, Path(text_path)))
            if mat_name or slot_pairs:
                dae_bindings.append(
                    ImportedMaterialBinding(
                        submesh_index=sm_index,
                        submesh_name=str(getattr(submesh, "name", "") or ""),
                        material_name=mat_name,
                        alpha_mode=str(getattr(submesh, "preview_alpha_mode", "") or ""),
                        double_sided=bool(getattr(submesh, "preview_double_sided", False)),
                        texture_slots=tuple(slot_pairs),
                    )
                )
        diagnostics = (
            (f"Attached {attached_slots:,} sibling DAE texture support slot(s) by filename fallback.",)
            if attached_slots
            else ()
        )
        return ensure_external_scene_uvs(
            _result_with_external_audit(
                source_path,
                SceneImportResult(
                    mesh=mesh,
                    diagnostics=diagnostics,
                    discovered_texture_files=discovered_textures,
                    material_bindings=tuple(dae_bindings),
                ),
                enabled=include_external_audit,
            ),
            source_path,
            stop_event=stop_event,
        )
    if suffix in {".gltf", ".glb"}:
        return _import_gltf_result(source_path, preserve_authoring=preserve_authoring,
                                   preserve_skinning=preserve_skinning,
                                   attach_roundtrip_sidecar=attach_roundtrip_sidecar,
                                   include_external_audit=include_external_audit,
                                   tolerate_missing_texture_files=tolerate_missing_texture_files, stop_event=stop_event)
    if suffix == ".fbx":
        return _import_fbx_result(source_path, blender_path=blender_path, preserve_authoring=preserve_authoring,
                                  preserve_skinning=preserve_skinning,
                                  attach_roundtrip_sidecar=attach_roundtrip_sidecar,
                                  include_external_audit=include_external_audit, tolerate_missing_texture_files=tolerate_missing_texture_files, stop_event=stop_event)
    if suffix in LOCAL_ARCHIVE_MESH_IMPORT_EXTENSIONS:
        source_data = source_path.read_bytes()
        mesh = parse_mesh(source_data, source_path.as_posix())
        raise_if_cancelled(stop_event, "Scene import cancelled.")
        if not mesh.submeshes or mesh.total_faces <= 0:
            raise ValueError(f"{source_path.suffix.upper().lstrip('.')} source did not contain recoverable mesh geometry: {source_path}")
        discovered_files = discover_local_mesh_supplemental_files(source_path, mesh)
        raise_if_cancelled(stop_event, "Scene import cancelled.")
        discovered_textures = tuple(path for path in discovered_files if path.suffix.lower() in SCENE_TEXTURE_SOURCE_EXTENSIONS)
        discovered_supplemental = tuple(
            path
            for path in discovered_files
            if path.suffix.lower() in SCENE_SIDECAR_SOURCE_EXTENSIONS
            or path.suffix.lower() in SCENE_COMPANION_SOURCE_EXTENSIONS
        )
        discovered_sidecars = tuple(path for path in discovered_supplemental if path.suffix.lower() in SCENE_SIDECAR_SOURCE_EXTENSIONS)
        discovered_companions = tuple(
            path for path in discovered_supplemental if path.suffix.lower() in SCENE_COMPANION_SOURCE_EXTENSIONS
        )
        diagnostics = [
            f"Parsed local {source_path.suffix.upper().lstrip('.')} mesh source for Mesh Replacement.",
        ]
        _attach_loose_character_presentation(source_path, mesh, source_data, diagnostics, stop_event)
        if mesh.has_bones:
            diagnostics.append(
                "Source bone weights were detected; Mesh Replacement uses the selected target's donor skeleton/layout."
            )
        if discovered_sidecars:
            diagnostics.append(f"Discovered {len(discovered_sidecars):,} local material sidecar file(s).")
        if discovered_companions:
            diagnostics.append(f"Discovered {len(discovered_companions):,} local Crimson companion metadata file(s).")
        if discovered_textures:
            diagnostics.append(f"Discovered {len(discovered_textures):,} local DDS/texture file(s).")
        return _result_with_external_audit(
            source_path,
            SceneImportResult(
                mesh=mesh,
                diagnostics=tuple(diagnostics),
                discovered_texture_files=discovered_textures,
                discovered_supplemental_files=discovered_supplemental,
            ),
            enabled=include_external_audit,
        )
    if suffix in {".blend", ".usd", ".usda", ".usdc", ".usdz"}:
        raise ValueError(
            f"{source_path.suffix.upper().lstrip('.')} files are browsable but not preview-importable in this build. "
            "Export OBJ, DAE, GLB, or glTF to keep material/texture preview support without external converter dependencies."
        )
    raise ValueError(f"Unsupported mesh import format: {source_path.suffix or source_path.name}")


def _import_zip_result(source_path, *, selected_member, include_external_audit, tolerate_missing_texture_files, stop_event, preserve_authoring, preserve_skinning, attach_roundtrip_sidecar=True, blender_path):
    from cdmw.core.model_catalogue import resolve_importable_model_path, zip_importable_member_refs

    members = zip_importable_member_refs(source_path, stop_event=stop_event)
    resolved_path = resolve_importable_model_path(
        source_path,
        selected_member=selected_member,
        stop_event=stop_event,
    )
    if resolved_path is None:
        raise ValueError(
            f"ZIP file does not contain an importable model: {source_path}. "
            "Expected OBJ, FBX, DAE, glTF, GLB, PAC, PAM, or PAMLOD."
        )
    result = import_scene_mesh_with_report(
        resolved_path,
        include_external_audit=include_external_audit,
        tolerate_missing_texture_files=tolerate_missing_texture_files,
        stop_event=stop_event,
        preserve_authoring=preserve_authoring,
        preserve_skinning=preserve_skinning,
        attach_roundtrip_sidecar=attach_roundtrip_sidecar,
        blender_path=blender_path,
    )
    member_label = str(selected_member or (members[0] if members else resolved_path.name)).replace("\\", "/")
    result.diagnostics = (
        f"Resolved ZIP archive {source_path.name} to {member_label}.",
    ) + tuple(result.diagnostics or ())
    return result


def _import_gltf_result(source_path, *, preserve_authoring, preserve_skinning, attach_roundtrip_sidecar=True, include_external_audit, tolerate_missing_texture_files, stop_event):
    from .mesh_glb_interchange import _load_glb_roundtrip_sidecar
    from .mesh_obj_importer import roundtrip_companion_path
    sidecar = (
        _load_glb_roundtrip_sidecar(source_path)
        if attach_roundtrip_sidecar and roundtrip_companion_path(source_path) is not None
        else None
    )
    effective_preserve = bool(preserve_authoring or sidecar is not None)
    result = import_gltf(
        source_path,
        include_external_audit=include_external_audit,
        tolerate_missing_texture_files=tolerate_missing_texture_files,
        stop_event=stop_event,
        preserve_authoring=effective_preserve,
        preserve_skinning=preserve_skinning,
    )
    raise_if_cancelled(stop_event, "Scene import cancelled.")
    if sidecar is not None:
        _attach_scene_roundtrip_companion(result, sidecar, source_path.name)
    if not preserve_authoring:
        result = ensure_external_scene_uvs(result, source_path, stop_event=stop_event)
    result.uvs_v_flipped = not effective_preserve
    return result


def _attach_scene_roundtrip_companion(result, sidecar, source_name):
    from .mesh_glb_interchange import _attach_glb_sidecar
    from .mesh_interchange_materials import companion_material_slots
    original_parts = tuple(result.mesh.submeshes)
    _attach_glb_sidecar(result.mesh, sidecar, source_name)
    indices = {id(part): index for index, part in enumerate(result.mesh.submeshes)}
    bindings, paths = [], list(result.discovered_texture_files)
    for binding in result.material_bindings:
        if not 0 <= binding.submesh_index < len(original_parts):
            bindings.append(binding)
            continue
        part = original_parts[binding.submesh_index]
        slots = dict(binding.texture_slots)
        for slot in companion_material_slots(part.interchange_material):
            slots.setdefault(slot.slot_kind, Path(slot.path))
        paths.extend(slots.values())
        bindings.append(replace(binding, submesh_index=indices[id(part)], submesh_name=part.name,
                                texture_slots=tuple(slots.items())))
    result.material_bindings = tuple(sorted(bindings, key=lambda binding: binding.submesh_index))
    result.discovered_texture_files = tuple(_dedupe_paths(paths))


def _import_fbx_result(source_path, *, blender_path, preserve_authoring, preserve_skinning=False, attach_roundtrip_sidecar=True, include_external_audit, tolerate_missing_texture_files, stop_event):
    import hashlib
    import tempfile
    from cdmw.services.fbx_blender_conversion import configured_blender, convert_fbx_to_glb, copy_loose_textures
    from .mesh_glb_interchange import _load_glb_roundtrip_sidecar
    from .mesh_obj_importer import roundtrip_companion_path
    sidecar = (
        _load_glb_roundtrip_sidecar(source_path)
        if attach_roundtrip_sidecar and roundtrip_companion_path(source_path) is not None
        else None
    )
    cache = Path(tempfile.gettempdir()) / "cdmw_fbx_import" / hashlib.sha256(source_path.read_bytes()).hexdigest()
    copy_loose_textures(source_path.parent, cache, stop_event)
    conversion = convert_fbx_to_glb(source_path, blender_path or configured_blender(), output_dir=cache, stop_event=stop_event)
    result = import_gltf(conversion.glb, include_external_audit=include_external_audit,
                         tolerate_missing_texture_files=tolerate_missing_texture_files, stop_event=stop_event,
                         preserve_authoring=preserve_authoring or sidecar is not None,
                         preserve_skinning=preserve_skinning)
    result.mesh.path = str(source_path)
    result.mesh.format = "fbx"
    result.diagnostics = (conversion.summary(source_path),) + tuple(result.diagnostics)
    # An FBX returned from Blender may retain its CDMW companion.
    if sidecar is not None:
        _attach_scene_roundtrip_companion(result, sidecar, source_path.name)
    return result if preserve_authoring else ensure_external_scene_uvs(result, source_path, stop_event=stop_event)


def import_fbx(path: str | Path, *, blender_path: str = "", stop_event: Optional[threading.Event] = None) -> ParsedMesh:
    return import_scene_mesh_with_report(path, preserve_authoring=True, blender_path=blender_path, stop_event=stop_event).mesh
