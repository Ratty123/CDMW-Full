from __future__ import annotations

import dataclasses
import json
import copy
import re
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from cdmw.core.atomic_file import atomic_publish_files, atomic_write_text
from cdmw.core.common import RunCancelled, raise_if_cancelled
from cdmw.core.archive_loose_export import _export_related_archive_entries, _sha256_file
from cdmw.core.archive_modding_constants import ARCHIVE_MESH_EXTENSIONS
from cdmw.core.archive_mesh_types import MeshExportResult
from cdmw.core.archive_patching import _safe_log
from cdmw.core.skeleton_resolver import SkeletonResolveReport, build_skin_binding_map, resolve_skeleton_for_model
from cdmw.models import ArchiveEntry, ArchiveModelTextureReference
from cdmw.modding.mesh_exporter import export_fbx, export_fbx_with_skeleton, export_obj, write_roundtrip_manifest
from cdmw.modding.mesh_glb_interchange import export_glb
from cdmw.modding.mesh_parser import ParsedMesh, parse_mesh
from cdmw.modding.skeleton_parser import Skeleton, parse_pab

def _mesh_export_basename(entry: ArchiveEntry) -> str:
    stem = PurePosixPath(str(entry.path or "").replace("\\", "/")).stem.strip()
    safe_stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", stem).strip(" ._")
    return safe_stem or "archive_mesh"


_EXPORT_MTL_VISIBLE_TEXTURE_TERMS = (
    "base",
    "basecolor",
    "base_color",
    "color",
    "colour",
    "albedo",
    "diffuse",
    "detaildiffuse",
    "diffusemask",
)
_EXPORT_MTL_SUPPORT_TEXTURE_TERMS = (
    "normal",
    "height",
    "disp",
    "displacement",
    "material",
    "rough",
    "metal",
    "spec",
    "masktexture",
    "_ma",
    "_mg",
    "_sp",
)
_EXPORT_MTL_SUPPORT_SUFFIXES = (
    "_n",
    "_normal",
    "_ma",
    "_mg",
    "_sp",
    "_h",
    "_height",
    "_disp",
    "_displacement",
)


def _normalize_export_texture_alias(value: str) -> str:
    text = str(value or "").strip().replace("\\", "/")
    if not text:
        return ""
    if "/" in text:
        text = PurePosixPath(text).stem
    return re.sub(r"[^a-z0-9]+", "", text.casefold())


def _resolved_export_texture_path(reference: ArchiveModelTextureReference) -> str:
    for value in (
        getattr(reference, "resolved_archive_path", ""),
        getattr(reference, "reference_name", ""),
    ):
        normalized = str(value or "").strip().replace("\\", "/")
        if normalized.lower().endswith(".dds"):
            return normalized
    return ""


def _export_mtl_visible_texture_priority(reference: ArchiveModelTextureReference) -> int:
    resolved_path = _resolved_export_texture_path(reference)
    if not resolved_path:
        return 0
    basename_stem = PurePosixPath(resolved_path).stem.casefold()
    combined = " ".join(
        str(value or "").strip().casefold()
        for value in (
            getattr(reference, "semantic_label", ""),
            getattr(reference, "semantic_hint", ""),
            getattr(reference, "sidecar_parameter_name", ""),
            getattr(reference, "texture_role", ""),
            getattr(reference, "reference_name", ""),
            resolved_path,
        )
    )
    has_visible_hint = any(term in combined for term in _EXPORT_MTL_VISIBLE_TEXTURE_TERMS)
    has_support_hint = any(term in combined for term in _EXPORT_MTL_SUPPORT_TEXTURE_TERMS)
    has_support_suffix = any(basename_stem.endswith(suffix) for suffix in _EXPORT_MTL_SUPPORT_SUFFIXES)
    if (has_support_hint or has_support_suffix) and not has_visible_hint:
        return 0

    priority = 20
    if "base" in combined or "basecolor" in combined or "albedo" in combined:
        priority += 50
    if "diffuse" in combined or "detaildiffuse" in combined:
        priority += 45
    if "sidecar" in str(getattr(reference, "relation_reason", "") or "").casefold():
        priority += 10
    confidence = str(getattr(reference, "relation_confidence", "") or "").casefold()
    if confidence in {"authoritative", "exact_path"}:
        priority += 10
    if not has_visible_hint and has_support_suffix:
        return 0
    return priority


def _build_export_mtl_texture_overrides(
    parsed_mesh: ParsedMesh,
    texture_references: Sequence[ArchiveModelTextureReference],
) -> Dict[str, str]:
    material_by_alias: Dict[str, str] = {}
    for submesh in parsed_mesh.submeshes:
        material_name = str(submesh.material or submesh.name or "").strip()
        if not material_name:
            continue
        for alias in (submesh.name, submesh.material, submesh.texture):
            normalized_alias = _normalize_export_texture_alias(alias)
            if normalized_alias:
                material_by_alias.setdefault(normalized_alias, material_name)

    best_by_material: Dict[str, Tuple[int, str]] = {}
    for reference in texture_references:
        priority = _export_mtl_visible_texture_priority(reference)
        if priority <= 0:
            continue
        resolved_path = _resolved_export_texture_path(reference)
        if not resolved_path:
            continue
        candidate_aliases = (
            getattr(reference, "material_name", ""),
            getattr(reference, "linked_mesh_path", ""),
            getattr(reference, "part_name", ""),
            getattr(reference, "reference_name", ""),
            resolved_path,
        )
        matched_material = ""
        for alias in candidate_aliases:
            normalized_alias = _normalize_export_texture_alias(str(alias or ""))
            if normalized_alias in material_by_alias:
                matched_material = material_by_alias[normalized_alias]
                break
        if not matched_material:
            continue
        previous = best_by_material.get(matched_material)
        if previous is None or priority > previous[0]:
            best_by_material[matched_material] = (priority, resolved_path)
    return {material: path for material, (_priority, path) in best_by_material.items()}


def _export_mtl_local_texture_reference(output_dir: Path, archive_texture_path: str) -> str:
    from cdmw.core.archive_model_texture_semantics import _is_placeholder_model_texture

    normalized = str(archive_texture_path or "").strip().replace("\\", "/")
    if not normalized or _is_placeholder_model_texture(normalized):
        return ""
    parts = PurePosixPath(normalized).parts
    copied_candidate = output_dir / "referenced_files"
    for part in parts:
        copied_candidate /= part
    if copied_candidate.is_file():
        return PurePosixPath("referenced_files").joinpath(*parts).as_posix()
    return PurePosixPath(normalized).name


def _fbx_export_texture_mesh(mesh: ParsedMesh, references: Sequence[ArchiveModelTextureReference], output_dir: Path) -> ParsedMesh:
    """Use portable published texture paths without changing source materials."""
    overrides = _build_export_mtl_texture_overrides(mesh, references)
    result = copy.copy(mesh)
    result.submeshes = []
    for part in mesh.submeshes:
        clone = copy.copy(part)
        overrides_map = getattr(part, "preview_native_material_overrides", None)
        has_preview_core = isinstance(overrides_map, Mapping) and "preview_core_material_source" in overrides_map
        existing_slots = list(getattr(part, "texture_slots", ()) or ())
        resolved_slot_kinds = {
            str(kind or "").strip().casefold()
            for kind, slot_path in existing_slots
            if str(slot_path or "").strip() and Path(str(slot_path)).is_file()
        }
        if has_preview_core:
            clone.texture_slots = existing_slots
            result.submeshes.append(clone)
            continue
        texture = overrides.get(str(part.material or part.name or "").strip(), part.texture)
        local_ref = _export_mtl_local_texture_reference(output_dir, texture)
        if "base" not in resolved_slot_kinds or (local_ref and (output_dir / local_ref).is_file()):
            clone.texture = local_ref
        clone.texture_slots = list(existing_slots)
        aliases = {_normalize_export_texture_alias(value) for value in (part.name, part.material, part.texture) if value}
        for reference in references:
            if not aliases.intersection({_normalize_export_texture_alias(str(value or "")) for value in (
                reference.material_name, reference.part_name, reference.linked_mesh_path)}):
                continue
            text = " ".join(str(value or "").casefold() for value in (
                reference.semantic_label, reference.semantic_hint, reference.sidecar_parameter_name))
            kind = next((kind for token, kind in (("normal", "normal"), ("rough", "roughness"),
                                                 ("metal", "metallic"), ("emiss", "emission"), ("material", "material"),
                                                 ("occlusion", "occlusion"), ("opacity", "opacity")) if token in text), "")
            if kind:
                mapped_ref = _export_mtl_local_texture_reference(output_dir, _resolved_export_texture_path(reference))
                if kind in resolved_slot_kinds and not (mapped_ref and (output_dir / mapped_ref).is_file()):
                    continue
                clone.texture_slots.append((kind, mapped_ref))
        result.submeshes.append(clone)
    return result


def _rewrite_export_mtl_map_kd(
    mtl_path: Path,
    texture_overrides: Mapping[str, str],
    output_dir: Path,
) -> int:
    from cdmw.core.archive_model_texture_semantics import _is_placeholder_model_texture

    if not mtl_path.is_file():
        return 0
    lines = mtl_path.read_text(encoding="utf-8").splitlines()
    rewritten: List[str] = []
    current_material = ""
    changed = 0
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("newmtl "):
            current_material = stripped[7:].strip()
        if stripped.startswith("map_Kd ") and _is_placeholder_model_texture(texture_overrides.get(current_material, stripped[7:])):
            changed += 1
            continue
        if current_material in texture_overrides and stripped.startswith("map_Kd "):
            texture_reference = _export_mtl_local_texture_reference(output_dir, texture_overrides[current_material])
            if texture_reference:
                replacement = f"map_Kd {texture_reference}"
                if line != replacement:
                    line = replacement
                    changed += 1
        rewritten.append(line)
    if changed:
        atomic_write_text(mtl_path, "\n".join(rewritten) + "\n")
    return changed


def _parse_archive_mesh(
    entry: ArchiveEntry,
    *,
    stop_event: object = None,
) -> ParsedMesh:
    from cdmw.core.archive_extraction import read_archive_entry_data

    data, _decompressed, note = read_archive_entry_data(entry, stop_event=stop_event)
    if "PartialRaw" in str(note):
        raise ValueError(
            f"Cannot convert {entry.path}: the archive returned incomplete mesh data (PartialRaw). "
            "Export a complete mesh or select its PAMLOD companion explicitly."
        )
    mesh = parse_mesh(data, entry.path)
    setattr(mesh, "_cdmw_original_data", bytes(data))
    return mesh


def _archive_family_graph_payload(family_graph: object) -> Dict[str, object]:
    if family_graph is None:
        return {}
    return {
        "root_path": getattr(family_graph, "root_path", ""),
        "family_key": getattr(family_graph, "family_key", ""),
        "members": list(getattr(family_graph, "members", ()) or ()),
        "grouped_paths": {
            key: list(value)
            for key, value in getattr(family_graph, "grouped_paths", {}).items()
        },
        "relations": [
            {
                "source_path": getattr(relation, "source_path", ""),
                "target_path": getattr(relation, "target_path", ""),
                "relation_kind": getattr(relation, "relation_kind", ""),
                "confidence": getattr(relation, "confidence", ""),
                "role_label": getattr(relation, "role_label", ""),
                "reason": getattr(relation, "reason", ""),
                "semantic_label": getattr(relation, "semantic_label", ""),
                "semantic_hint": getattr(relation, "semantic_hint", ""),
                "sidecar_parameter_name": getattr(relation, "sidecar_parameter_name", ""),
                "material_name": getattr(relation, "material_name", ""),
                "package_label": getattr(relation, "package_label", ""),
            }
            for relation in getattr(family_graph, "relations", ()) or ()
        ],
    }


def _find_matching_skeleton_entry(
    entry: ArchiveEntry,
    *,
    archive_entries_by_normalized_path: Optional[Mapping[str, Sequence[ArchiveEntry]]] = None,
    archive_entries_by_basename: Optional[Mapping[str, Sequence[ArchiveEntry]]] = None,
    stop_event: object = None,
) -> tuple[Optional[ArchiveEntry], str, Tuple[str, ...], SkeletonResolveReport]:
    from cdmw.core.archive_extraction import read_archive_entry_data

    try:
        pac_data, _decompressed, _note = read_archive_entry_data(entry, stop_event=stop_event)
    except Exception:
        pac_data = b""

    def _read_candidate(candidate: ArchiveEntry) -> bytes:
        payload, _decompressed, _note = read_archive_entry_data(candidate, stop_event=stop_event)
        return payload

    skeleton_entry, report = resolve_skeleton_for_model(
        entry,
        (),
        archive_entries_by_normalized_path=archive_entries_by_normalized_path,
        archive_entries_by_basename=archive_entries_by_basename,
        pac_data=pac_data,
        read_entry_data=_read_candidate,
    )
    if skeleton_entry is not None:
        return skeleton_entry, "", tuple(report.attempted_paths), report
    detail = _no_rig_detail(report) or (
        (report.blocking_errors[0]
         if report.blocking_errors
         else f"Could not resolve a matching PAB skeleton for {entry.path}.")
        + _checked_skeletons_detail(report)
    )
    return None, detail, tuple(report.attempted_paths), report


def _no_rig_detail(report: SkeletonResolveReport) -> str:
    """Why a model whose bone list no checked skeleton holds has no rig to export with.

    A few NPC pieces name a bone or two that no skeleton in the game contains, so
    even their race's rig cannot carry their weights. That is the model, not a
    lookup that could be retried.
    """

    near = [candidate for candidate in report.candidates if candidate.palette_size and candidate.palette_misses]
    if not near or any(candidate.palette_hits for candidate in report.candidates):
        return ""
    closest = min(near, key=lambda candidate: (candidate.palette_misses, candidate.path))
    missing = closest.palette_misses
    if missing * 10 > closest.palette_size:
        # Far from every checked skeleton: the model's own rig was not found, which
        # says nothing about whether it has one.
        return ""
    name = PurePosixPath(str(closest.path).replace("\\", "/")).name
    return (
        "This model has no rig: no skeleton holds all of the bones it is skinned to. "
        f"The closest, {name}, lacks {missing} of its {closest.palette_size} bone{'s' if closest.palette_size != 1 else ''}. "
        "It can be exported only without a skeleton, so it will have no skin weights."
    )


def _checked_skeletons_detail(report: SkeletonResolveReport, limit: int = 5) -> str:
    """The skeleton files a refused lookup actually checked, or the names it found none of.

    The searched names are not proof that a file was there: listing them as "tried"
    once implied that a rig had been checked and rejected when it was never found.
    """

    checked = sorted(report.candidates, key=lambda candidate: (
        candidate.palette_misses if candidate.palette_size else 1 << 30, candidate.path))
    if checked:
        def describe(candidate) -> str:
            name = PurePosixPath(str(candidate.path).replace("\\", "/")).name
            if candidate.palette_size:
                return f"{name} (lacks {candidate.palette_misses} of the model's {candidate.palette_size} bones)"
            return name
        preview = ", ".join(describe(candidate) for candidate in checked[:limit])
        return f"\nSkeletons checked: {preview}" + (" ..." if len(checked) > limit else "")
    if report.attempted_paths:
        preview = ", ".join(report.attempted_paths[:limit]) + (" ..." if len(report.attempted_paths) > limit else "")
        return f"\nNo skeleton file was found. Looked for: {preview}"
    return ""


def _appearance_fbx_mesh(
    entry: ArchiveEntry,
    parsed_mesh: ParsedMesh,
    skeleton: Skeleton,
    bone_palette: Sequence[int] | None,
    path_index: Optional[Mapping[str, Sequence[ArchiveEntry]]],
    basename_index: Optional[Mapping[str, Sequence[ArchiveEntry]]],
    stop_event: object = None,
    authored_descriptor: ArchiveEntry | None = None,
) -> tuple[ParsedMesh, Tuple[str, ...]]:
    if entry.extension != ".pac" or not bone_palette:
        return parsed_mesh, ()
    from cdmw.core.archive_mesh_appearance import apply_archive_mesh_appearance

    return apply_archive_mesh_appearance(
        entry,
        parsed_mesh,
        getattr(parsed_mesh, "_cdmw_original_data", b"") or b"",
        archive_entries_by_normalized_path=path_index or {},
        archive_entries_by_basename=basename_index or {},
        include_morph_targets=True,
        skeleton=skeleton,
        bone_palette=bone_palette,
        stop_event=stop_event,
        authored_descriptor=authored_descriptor,
    )


def _append_skeleton_resolution_summary(
    summary_lines: List[str],
    report: SkeletonResolveReport,
) -> None:
    summary_lines.append(
        f"Skeleton confidence: {report.confidence}"
        + (f" ({report.reason})" if report.reason else "")
    )
    for label, value in (
        ("Skeleton descriptor", report.descriptor_path),
        ("Skeleton resolver PAB descriptor", report.skeleton_descriptor_path),
        ("Skeleton resolver context variation", report.skeleton_variation_path),
        ("Skeleton resolver morph descriptor", report.morph_descriptor_path),
        ("Skeleton resolver morph targets", report.morph_target_path),
    ):
        if value:
            summary_lines.append(f"{label}: {value}")


def export_archive_mesh(
    entry: ArchiveEntry,
    output_dir: Path,
    export_format: str,
    *,
    archive_entries_by_normalized_path: Optional[Mapping[str, Sequence[ArchiveEntry]]] = None,
    archive_entries_by_basename: Optional[Mapping[str, Sequence[ArchiveEntry]]] = None,
    related_entries: Sequence[ArchiveEntry] = (),
    allow_missing_skeleton: bool = False,
    resolve_skeleton_for_obj: bool = False,
    model_texture_references: Optional[Sequence[ArchiveModelTextureReference]] = None,
    asset_family_graph: object = None,
    build_preview_context: bool = True,
    on_log: Optional[Callable[[str], None]] = None, stop_event: object = None,
    authored_descriptor: ArchiveEntry | None = None,
    keep_changed_files: bool = False,
    texture_max_dimension: int = 0,
) -> MeshExportResult:
    """Publish a complete export; OBJ keeps source coordinates unless appearance is requested.

    ``authored_descriptor`` is the prefab descriptor a character appearance binds
    to this PAC. Its skeleton variation and morph set replace the PAC's own, so a
    head that reuses another head's mesh exports with its own face shape.

    ``keep_changed_files`` refuses to replace a file in ``output_dir`` whose bytes
    differ from the new export: an earlier export of a same-named model, or the
    edit saved over it. Identical files, such as a texture two exports share, are
    published as before.
    """
    raise_if_cancelled(stop_event)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".cdmw-mesh-export-", dir=output_dir) as temporary:
        staging = Path(temporary)
        result = _export_archive_mesh_staged(
            entry, staging, export_format,
            archive_entries_by_normalized_path=archive_entries_by_normalized_path,
            archive_entries_by_basename=archive_entries_by_basename,
            related_entries=related_entries,
            allow_missing_skeleton=allow_missing_skeleton,
            resolve_skeleton_for_obj=resolve_skeleton_for_obj,
            model_texture_references=model_texture_references,
            asset_family_graph=asset_family_graph,
            build_preview_context=build_preview_context,
            on_log=on_log, stop_event=stop_event,
            authored_descriptor=authored_descriptor,
            texture_max_dimension=texture_max_dimension,
        )
        raise_if_cancelled(stop_event)
        publication = {path: output_dir / path.relative_to(staging) for path in result.output_paths}
        if keep_changed_files:
            changed = sorted(target for source, target in publication.items()
                             if target.exists() and (not target.is_file() or target.read_bytes() != source.read_bytes()))
            if changed:
                raise ValueError(
                    f"{changed[0].relative_to(output_dir).as_posix()} already exists in {output_dir} with different "
                    "contents. Choose an empty folder, so the earlier export, or an edit saved over it, is kept."
                )
        # Cancellation is checked before the indivisible, rollback-capable publish.
        atomic_publish_files(publication)
        return dataclasses.replace(result, output_paths=list(publication.values()))


def _archive_export_companion_metadata(
    related_entries: Sequence[ArchiveEntry], output_dir: Path,
) -> Tuple[List[str], Dict[str, str]]:
    selected_companion_files: List[str] = []
    seen_selected_companion_files: set[str] = set()
    sidecar_hashes: Dict[str, str] = {}
    for related_entry in related_entries:
        if not isinstance(related_entry, ArchiveEntry):
            continue
        normalized_related_path = related_entry.path.replace("\\", "/").strip()
        normalized_related_key = normalized_related_path.lower()
        if normalized_related_path and normalized_related_key not in seen_selected_companion_files:
            seen_selected_companion_files.add(normalized_related_key)
            selected_companion_files.append(normalized_related_path)
        related_extension = related_entry.extension.lower()
        related_basename = PurePosixPath(normalized_related_path).name.lower()
        if related_extension in {".xml", ".pami", ".json"} or related_basename.endswith("_xml"):
            copied_sidecar_path = (output_dir / "referenced_files").joinpath(
                *PurePosixPath(normalized_related_path).parts
            )
            if copied_sidecar_path.is_file():
                sidecar_hashes[normalized_related_path] = _sha256_file(copied_sidecar_path)
    return selected_companion_files, sidecar_hashes


def _merge_interchange_export_metadata(manifest_target_path, extra_payload):
    exporter_sidecar = Path(f"{manifest_target_path}.meta.json")
    if exporter_sidecar.is_file():
        exporter_metadata = json.loads(exporter_sidecar.read_text(encoding="utf-8"))
        for key in ("interchange_report", "interchange_rig_pose", "interchange_joint_slots", "interchange_texture_sources", "interchange_source_skins", "interchange_normal_spaces", "allowed_edit_operations",
                    "interchange_nodes", "interchange_animations"):
            if key in exporter_metadata:
                extra_payload[key] = exporter_metadata[key]


def _key_texture_sources_by_manifest_references(extra_payload, manifest_mesh, texture_references, output_dir):
    """Name each portable texture copy by the texture string the manifest records too.

    The writer keyed its ``textures/`` copies by the paths of the mesh it wrote, which
    carries the resolved archive textures; the manifest is written from the source mesh
    and records its own texture strings. The same part's same slot names the same
    texture in both, so a return from a moved package finds the copy either way.
    """
    sources = dict(extra_payload.get("interchange_texture_sources") or {})
    if not sources:
        return
    from cdmw.modding.mesh_interchange_materials import interchange_material

    written = _fbx_export_texture_mesh(manifest_mesh, texture_references or (), output_dir)
    for source_part, written_part in zip(manifest_mesh.submeshes, written.submeshes):
        written_textures = interchange_material(written_part).get("textures", {})
        for slot, info in interchange_material(source_part).get("textures", {}).items():
            reference = str(info.get("path", "") or "")
            portable = sources.get(str(written_textures.get(slot, {}).get("path", "") or ""))
            if reference and portable:
                sources.setdefault(reference, portable)
    extra_payload["interchange_texture_sources"] = sources


def _append_interchange_export_companions(output_dir, output_paths, extra_payload, on_log):
    texture_dir = output_dir / "textures"
    if texture_dir.is_dir():
        output_paths.extend(path for path in sorted(texture_dir.rglob("*")) if path.is_file() and path not in output_paths)
    report = extra_payload.get("interchange_report", {})
    for message in (*report.get("missing_textures", []), *report.get("omitted_from_interchange", [])):
        _safe_log(on_log, f"Interchange warning: {message}")


def _write_archive_export_manifest(
    entry: ArchiveEntry, parsed_mesh: ParsedMesh, manifest_mesh: ParsedMesh,
    output_dir: Path, output_paths: List[Path], skeleton: Optional[Skeleton],
    skeleton_entry: Optional[ArchiveEntry], skeleton_resolve_report: Optional[SkeletonResolveReport],
    related_entries: Sequence[ArchiveEntry],
    model_texture_references: Optional[Sequence[ArchiveModelTextureReference]], asset_family_graph: object,
    archive_entries_by_normalized_path: Optional[Mapping[str, Sequence[ArchiveEntry]]],
    archive_entries_by_basename: Optional[Mapping[str, Sequence[ArchiveEntry]]],
    build_preview_context: bool, obj_appearance_baked: bool, on_log: Optional[Callable[[str], None]],
) -> None:
    manifest_target_path = next(
        (
            path for path in output_paths
            if path.suffix.lower() in {".glb", ".fbx", ".obj"}
        ),
        None,
    )
    if manifest_target_path is not None:
        # One try covers several stages; track which one is running so a failure
        # in an early stage is not reported as a round-trip manifest problem.
        manifest_stage = "archive preview metadata rebuild"
        try:
            manifest_texture_references = tuple(model_texture_references or ())
            manifest_family_graph = asset_family_graph
            if build_preview_context and not manifest_texture_references and manifest_family_graph is None:
                from cdmw.core.archive_preview_result_builder import build_archive_preview_result

                preview_result = build_archive_preview_result(
                    entry,
                    (),
                    texture_entries_by_normalized_path=(
                        dict(archive_entries_by_normalized_path) if archive_entries_by_normalized_path is not None else None
                    ),
                    texture_entries_by_basename=(
                        dict(archive_entries_by_basename) if archive_entries_by_basename is not None else None
                    ),
                )
                manifest_texture_references = tuple(getattr(preview_result, "model_texture_references", ()) or ())
                manifest_family_graph = getattr(preview_result, "asset_family_graph", None)
            elif not build_preview_context and not manifest_texture_references:
                _safe_log(on_log, "Skipped archive preview metadata rebuild for internal Modify Original clone.")
            paired_lod_target = ""
            if entry.extension == ".pam" and archive_entries_by_normalized_path is not None:
                paired_candidates = archive_entries_by_normalized_path.get(
                    str(PurePosixPath(entry.path).with_suffix(".pamlod")).replace("\\", "/").strip().lower(),
                    (),
                )
                if paired_candidates:
                    paired_lod_target = paired_candidates[0].path
            manifest_stage = "OBJ material texture rebinding"
            companion_path = ""
            if manifest_target_path.suffix.lower() == ".obj":
                companion_candidate = manifest_target_path.with_suffix(".mtl")
                if companion_candidate.is_file():
                    companion_path = str(companion_candidate)
                    rewritten_mtl_rows = 0 if Path(f"{manifest_target_path}.meta.json").is_file() else _rewrite_export_mtl_map_kd(
                        companion_candidate,
                        _build_export_mtl_texture_overrides(parsed_mesh, manifest_texture_references),
                        output_dir,
                    )
                    if rewritten_mtl_rows:
                        _safe_log(
                            on_log,
                            f"Updated {rewritten_mtl_rows:,} OBJ material texture binding(s) from resolved archive sidecar evidence.",
                        )
            selected_companion_files, sidecar_hashes = _archive_export_companion_metadata(related_entries, output_dir)
            exported_material_textures = {
                material: _export_mtl_local_texture_reference(output_dir, path)
                for material, path in _build_export_mtl_texture_overrides(parsed_mesh, manifest_texture_references).items()
            }
            if companion_path:
                from cdmw.modding.mesh_obj_importer import _load_obj_material_texture_map

                exported_material_textures.update(_load_obj_material_texture_map(str(manifest_target_path)))
            family_graph_payload = _archive_family_graph_payload(manifest_family_graph)
            texture_binding_rows = [
                {
                    "reference_name": reference.reference_name,
                    "resolved_archive_path": reference.resolved_archive_path,
                    "semantic_label": reference.semantic_label,
                    "semantic_hint": reference.semantic_hint,
                    "sidecar_parameter_name": reference.sidecar_parameter_name,
                    "material_name": reference.material_name,
                    "relation_group": reference.relation_group,
                }
                for reference in manifest_texture_references
                if str(getattr(reference, "relation_group", "") or "").strip() == "Textures"
            ]
            skeleton_resolver_payload = (
                dataclasses.asdict(skeleton_resolve_report)
                if skeleton_resolve_report is not None
                else {}
            )
            skin_binding_payload = (
                build_skin_binding_map(
                    skeleton,
                    (),
                    source_path=skeleton_entry.path if skeleton_entry is not None else entry.path,
                    strict=True,
                ).to_dict()
                if skeleton is not None and getattr(skeleton, "bones", None)
                else {}
            )
            extra_payload = {
                "source_archive_path": entry.path,
                "source_archive_format": entry.extension.lstrip(".").lower(),
                "export_format": manifest_target_path.suffix.lstrip(".").lower(),
                "selected_companion_files": selected_companion_files,
                "texture_bindings": texture_binding_rows,
                "texture_semantics": texture_binding_rows,
                "exported_material_textures": exported_material_textures,
                "sidecar_hashes": sidecar_hashes,
            }
            _merge_interchange_export_metadata(manifest_target_path, extra_payload)
            _key_texture_sources_by_manifest_references(extra_payload, manifest_mesh, model_texture_references, output_dir)
            if family_graph_payload:
                extra_payload["family_graph"] = family_graph_payload
            if paired_lod_target:
                extra_payload["paired_pamlod_target"] = paired_lod_target
            if skeleton_entry is not None:
                extra_payload["skeleton_identity"] = skeleton_entry.path
            if skeleton_resolver_payload:
                extra_payload["skeleton_resolver"] = skeleton_resolver_payload
            if skin_binding_payload:
                extra_payload["skin_binding_map"] = skin_binding_payload
            if obj_appearance_baked and getattr(manifest_mesh, "_cdmw_neutral_appearance", None) is None:
                # Neutral appearance is for interchange, not editable PAC source coordinates.
                extra_payload["allowed_edit_operations"] = []
                for rules_key in ("rules", "import_rules"):
                    extra_payload[rules_key] = {
                        "allow_position_edit": False, "allow_normal_edit": False,
                        "allow_uv_edit": False, "allow_topology_change": False,
                        "preserve_bone_weights": True, "require_source_asset_hash": True,
                    }
            manifest_stage = "round-trip manifest write"
            manifest_path = write_roundtrip_manifest(
                manifest_mesh,
                manifest_target_path,
                companion_path=companion_path,
                extra_payload=extra_payload,
            )
            if manifest_path not in output_paths:
                output_paths.append(manifest_path)
            _append_interchange_export_companions(output_dir, output_paths, extra_payload, on_log)
        except RunCancelled:
            raise
        except Exception as exc:
            raise RuntimeError(f"{manifest_stage} failed for {entry.path}: {exc}") from exc


def _archive_export_summary(
    entry: ArchiveEntry, parsed_mesh: ParsedMesh, export_kind: str, copied_related_count: int,
    appearance_notes: Tuple[str, ...], obj_appearance_baked: bool, skeleton_entry: Optional[ArchiveEntry],
    skeleton: Optional[Skeleton], skeleton_resolve_report: Optional[SkeletonResolveReport],
    skeleton_resolution_warning: str,
) -> List[str]:
    summary_lines = [
        f"Path: {entry.path}",
        f"Format: {parsed_mesh.format.upper()}",
        f"Submeshes: {len(parsed_mesh.submeshes):,}",
        f"Vertices: {parsed_mesh.total_vertices:,}",
        f"Faces: {parsed_mesh.total_faces:,}",
    ]
    if copied_related_count:
        summary_lines.append(f"Referenced files copied: {copied_related_count:,}")
    summary_lines.extend(appearance_notes)
    if obj_appearance_baked:
        if getattr(parsed_mesh, "_cdmw_neutral_appearance", None) is not None:
            summary_lines.append("OBJ contains neutral character appearance; keep its matching .obj.meta.json for source-coordinate reconstruction.")
        else:
            summary_lines.append("OBJ contains baked appearance without a reversible transform; source-asset round-trip edits are disabled.")
    if skeleton_entry is not None and skeleton is not None and skeleton.bones:
        summary_lines.append(f"Skeleton: {skeleton_entry.path}")
        summary_lines.append(f"Skeleton bones: {len(skeleton.bones):,}")
        if skeleton_resolve_report is not None:
            _append_skeleton_resolution_summary(summary_lines, skeleton_resolve_report)
    elif export_kind in {"glb", "fbx"} and entry.extension == ".pac":
        summary_lines.append("Skeleton: mesh-only export")
        if skeleton_resolution_warning:
            summary_lines.append(f"Skeleton fallback reason: {skeleton_resolution_warning}")
    return summary_lines


def _export_archive_mesh_staged(
    entry: ArchiveEntry,
    output_dir: Path,
    export_format: str,
    *,
    archive_entries_by_normalized_path: Optional[Mapping[str, Sequence[ArchiveEntry]]] = None,
    archive_entries_by_basename: Optional[Mapping[str, Sequence[ArchiveEntry]]] = None,
    related_entries: Sequence[ArchiveEntry] = (),
    allow_missing_skeleton: bool = False,
    resolve_skeleton_for_obj: bool = False,
    model_texture_references: Optional[Sequence[ArchiveModelTextureReference]] = None,
    asset_family_graph: object = None,
    build_preview_context: bool = True,
    on_log: Optional[Callable[[str], None]] = None, stop_event: object = None,
    authored_descriptor: ArchiveEntry | None = None,
    texture_max_dimension: int = 0,
) -> MeshExportResult:
    export_kind = export_format.strip().lower()
    texture_options = {"texture_max_dimension": texture_max_dimension} if texture_max_dimension else {}
    if export_kind not in {"glb", "fbx", "obj"}:
        raise ValueError(f"Unsupported mesh export format: {export_format}")
    if entry.extension not in ARCHIVE_MESH_EXTENSIONS:
        raise ValueError(f"{entry.path} is not a supported mesh entry.")

    parsed_mesh = _parse_archive_mesh(entry, stop_event=stop_event)
    if not parsed_mesh.submeshes and not parsed_mesh.lod_levels:
        raise ValueError("No geometry could be recovered from the selected mesh.")

    output_dir.mkdir(parents=True, exist_ok=True)
    basename = _mesh_export_basename(entry)
    _safe_log(on_log, f"Exporting {entry.path} as {export_kind.upper()}...")
    output_paths: List[Path] = []
    skeleton: Optional[Skeleton] = None
    skeleton_entry: Optional[ArchiveEntry] = None
    skeleton_resolution_warning = ""
    skeleton_resolve_report: Optional[SkeletonResolveReport] = None
    appearance_notes: Tuple[str, ...] = ()
    export_mesh = parsed_mesh
    manifest_mesh = parsed_mesh
    obj_appearance_baked = False
    copied_related_count = 0
    should_resolve_skeleton = entry.extension == ".pac" and (
        export_kind in {"glb", "fbx"} or bool(resolve_skeleton_for_obj)
    )
    if should_resolve_skeleton:
        skeleton_entry, skeleton_resolution_warning, _attempted_paths, skeleton_resolve_report = _find_matching_skeleton_entry(
            entry, archive_entries_by_normalized_path=archive_entries_by_normalized_path,
            archive_entries_by_basename=archive_entries_by_basename, stop_event=stop_event,
        )
    if export_kind in {"glb", "fbx"}:
        # Resolve before the writer so its material nodes reference the
        # same copied DDS files as OBJ. Paths stay relative after staged publish.
        if build_preview_context and not model_texture_references and asset_family_graph is None:
            from cdmw.core.archive_preview_result_builder import build_archive_preview_result

            preview = build_archive_preview_result(
                entry, (),
                texture_entries_by_normalized_path=dict(archive_entries_by_normalized_path) if archive_entries_by_normalized_path is not None else None,
                texture_entries_by_basename=dict(archive_entries_by_basename) if archive_entries_by_basename is not None else None,
            )
            model_texture_references = tuple(getattr(preview, "model_texture_references", ()) or ())
            asset_family_graph = getattr(preview, "asset_family_graph", None)
    if related_entries:
        # Before every writer: a material can only take a portable copy of a texture
        # that is already in referenced_files/.
        copied_paths = _export_related_archive_entries(related_entries, output_dir / "referenced_files", on_log=on_log, stop_event=stop_event)
        output_paths.extend(copied_paths)
        copied_related_count = len(copied_paths)
    attach_layered = bool(
        build_preview_context and (archive_entries_by_normalized_path or archive_entries_by_basename)
    )
    with TemporaryDirectory(prefix="cdmw_layered_export_") as layered_temp:
        layered_root = Path(layered_temp)
        layered_work_dir = layered_root / "work"
        layered_tex_dir = layered_root / "tex"
        if export_kind == "obj":
            if should_resolve_skeleton:
                from cdmw.core.archive_mesh_appearance import apply_archive_mesh_appearance, UnresolvedPacBonePaletteError

                try:
                    export_mesh, appearance_notes = apply_archive_mesh_appearance(
                        entry, parsed_mesh, getattr(parsed_mesh, "_cdmw_original_data", b""),
                        archive_entries_by_normalized_path=archive_entries_by_normalized_path or {},
                        archive_entries_by_basename=archive_entries_by_basename or {},
                        stop_event=stop_event,
                        authored_descriptor=authored_descriptor,
                    )
                except UnresolvedPacBonePaletteError:
                    appearance_notes = ("OBJ retains source coordinates because the PAC bone palette is unresolved; neutral appearance is unavailable.",)
                obj_appearance_baked = export_mesh is not parsed_mesh
            manifest_mesh = copy.copy(export_mesh)
            manifest_mesh.submeshes = [copy.copy(part) for part in export_mesh.submeshes]
            if attach_layered:
                from cdmw.services.mesh_export_materials import attach_layered_archive_materials

                attach_layered_archive_materials(
                    entry,
                    export_mesh,
                    work_dir=layered_work_dir,
                    tex_dir=layered_tex_dir,
                    by_path=archive_entries_by_normalized_path,
                    by_basename=archive_entries_by_basename,
                    stop_event=stop_event,
                )
            else:
                from cdmw.services.mesh_export_materials import attach_archive_game_material_provenance

                attach_archive_game_material_provenance(
                    entry,
                    export_mesh,
                    by_path=archive_entries_by_normalized_path,
                    by_basename=archive_entries_by_basename,
                )
            for idx, src_sub in enumerate(export_mesh.submeshes):
                if idx < len(manifest_mesh.submeshes):
                    prov = getattr(src_sub, "_cdmw_game_material_provenance", None)
                    if prov is not None:
                        manifest_mesh.submeshes[idx]._cdmw_game_material_provenance = copy.deepcopy(prov)
            output_paths[0:0] = [Path(path) for path in export_obj(
                _fbx_export_texture_mesh(export_mesh, model_texture_references or (), output_dir), str(output_dir), basename,
                **texture_options)]
        else:
            if entry.extension == ".pac":
                if skeleton_entry is not None:
                    from cdmw.core.archive_extraction import read_archive_entry_data

                    try:
                        skeleton_data, _decompressed, _note = read_archive_entry_data(skeleton_entry, stop_event=stop_event)
                        skeleton = parse_pab(skeleton_data, skeleton_entry.path)
                        if not skeleton.bones:
                            skeleton_resolution_warning = (
                                f"Matched skeleton {skeleton_entry.path} did not contain any bones."
                            )
                            skeleton = None
                    except Exception as exc:
                        raise_if_cancelled(stop_event)
                        skeleton_resolution_warning = (
                            f"Matched skeleton {skeleton_entry.path} could not be parsed: {exc}"
                        )
                        skeleton = None
                if skeleton is None and not allow_missing_skeleton:
                    confirmation_message = (
                        f"Export {entry.path} as {export_kind.upper()} without an armature?\n\n"
                        f"{skeleton_resolution_warning or 'No matching PAB skeleton could be resolved.'}\n\n"
                        f"Choose Yes to continue with a mesh-only {export_kind.upper()} export, or No to cancel."
                    )
                    return MeshExportResult(
                        output_paths=[],
                        summary_lines=[
                            f"Path: {entry.path}",
                            f"Format: {parsed_mesh.format.upper()}",
                            f"{export_kind.upper()} export is waiting for confirmation because no usable skeleton could be attached.",
                        ],
                        requires_confirmation=True,
                        confirmation_title=f"Export {export_kind.upper()} Without Skeleton?",
                        confirmation_message=confirmation_message,
                    )
            if skeleton is not None and skeleton.bones:
                # A PAC's influence slots index the file's own bone palette, so the skin can
                # only be bound once that palette is resolved against this skeleton. An empty
                # palette says so, and the export falls back to armature without binding.
                bone_palette: Optional[Sequence[int]] = None
                if entry.extension == ".pac":
                    from cdmw.modding.mesh_parser import resolve_pac_bone_palette

                    bone_palette = resolve_pac_bone_palette(
                        getattr(parsed_mesh, "_cdmw_original_data", b"") or b"", skeleton
                    )
                    if not bone_palette:
                        appearance_notes = (
                            "GLB retains source coordinates without skin weights because the PAC bone palette is unresolved."
                            if export_kind == "glb" else
                            "FBX retains source coordinates and an unbound armature because the PAC bone palette is unresolved.",
                        )
                        _safe_log(
                            on_log,
                            f"{entry.path}: no bone palette resolved against {skeleton_entry.path if skeleton_entry else 'the skeleton'}; "
                            "exporting without skin binding.",
                        )
                export_mesh, fbx_appearance_notes = _appearance_fbx_mesh(
                    entry,
                    parsed_mesh,
                    skeleton,
                    bone_palette,
                    archive_entries_by_normalized_path,
                    archive_entries_by_basename,
                    stop_event,
                    authored_descriptor,
                )
                appearance_notes += fbx_appearance_notes
                manifest_mesh = copy.copy(export_mesh)
                manifest_mesh.submeshes = [copy.copy(part) for part in export_mesh.submeshes]
                if attach_layered:
                    from cdmw.services.mesh_export_materials import attach_layered_archive_materials

                    attach_layered_archive_materials(
                        entry,
                        export_mesh,
                        work_dir=layered_work_dir,
                        tex_dir=layered_tex_dir,
                        by_path=archive_entries_by_normalized_path,
                        by_basename=archive_entries_by_basename,
                        stop_event=stop_event,
                    )
                else:
                    from cdmw.services.mesh_export_materials import attach_archive_game_material_provenance

                    attach_archive_game_material_provenance(
                        entry,
                        export_mesh,
                        by_path=archive_entries_by_normalized_path,
                        by_basename=archive_entries_by_basename,
                    )
                for idx, src_sub in enumerate(export_mesh.submeshes):
                    if idx < len(manifest_mesh.submeshes):
                        prov = getattr(src_sub, "_cdmw_game_material_provenance", None)
                        if prov is not None:
                            manifest_mesh.submeshes[idx]._cdmw_game_material_provenance = copy.deepcopy(prov)
                export_mesh = _fbx_export_texture_mesh(export_mesh, model_texture_references or (), output_dir)
                if export_kind == "glb":
                    output_paths[0:0] = [Path(path) for path in export_glb(
                        export_mesh, output_dir, basename, skeleton=skeleton, bone_palette=bone_palette,
                        **texture_options,
                    )]
                else:
                    output_paths.insert(0, Path(export_fbx_with_skeleton(
                        export_mesh, skeleton, str(output_dir), basename, bone_palette=bone_palette, **texture_options)))
            else:
                export_mesh = copy.copy(parsed_mesh)
                export_mesh.submeshes = [copy.copy(part) for part in parsed_mesh.submeshes]
                manifest_mesh = copy.copy(parsed_mesh)
                manifest_mesh.submeshes = [copy.copy(part) for part in parsed_mesh.submeshes]
                if attach_layered:
                    from cdmw.services.mesh_export_materials import attach_layered_archive_materials

                    attach_layered_archive_materials(
                        entry,
                        export_mesh,
                        work_dir=layered_work_dir,
                        tex_dir=layered_tex_dir,
                        by_path=archive_entries_by_normalized_path,
                        by_basename=archive_entries_by_basename,
                        stop_event=stop_event,
                    )
                else:
                    from cdmw.services.mesh_export_materials import attach_archive_game_material_provenance

                    attach_archive_game_material_provenance(
                        entry,
                        export_mesh,
                        by_path=archive_entries_by_normalized_path,
                        by_basename=archive_entries_by_basename,
                    )
                for idx, src_sub in enumerate(export_mesh.submeshes):
                    if idx < len(manifest_mesh.submeshes):
                        prov = getattr(src_sub, "_cdmw_game_material_provenance", None)
                        if prov is not None:
                            manifest_mesh.submeshes[idx]._cdmw_game_material_provenance = copy.deepcopy(prov)
                export_mesh = _fbx_export_texture_mesh(export_mesh, model_texture_references or (), output_dir)
                if export_kind == "glb":
                    output_paths[0:0] = [Path(path) for path in export_glb(export_mesh, output_dir, basename, **texture_options)]
                else:
                    output_paths.insert(0, Path(export_fbx(export_mesh, str(output_dir), basename, **texture_options)))

    _write_archive_export_manifest(
        entry, parsed_mesh, manifest_mesh,
        output_dir, output_paths, skeleton, skeleton_entry, skeleton_resolve_report,
        related_entries, model_texture_references, asset_family_graph,
        archive_entries_by_normalized_path, archive_entries_by_basename,
        build_preview_context and export_kind == "obj", obj_appearance_baked, on_log,
    )

    if authored_descriptor is not None:
        appearance_notes = (f"Appearance prefab: {authored_descriptor.path}", *appearance_notes)
    summary_lines = _archive_export_summary(
        entry, export_mesh, export_kind, copied_related_count, appearance_notes, obj_appearance_baked,
        skeleton_entry, skeleton, skeleton_resolve_report, skeleton_resolution_warning,
    )
    summary_lines.extend(_missing_texture_summary(output_paths))
    return MeshExportResult(output_paths=output_paths, summary_lines=summary_lines)


def _missing_texture_summary(output_paths: Sequence[Path], limit: int = 12) -> List[str]:
    """A texture left out of the exported model belongs in the result, not only the log."""
    mesh = next((Path(path) for path in output_paths if Path(path).suffix.lower() in {".glb", ".fbx", ".obj"}), None)
    if mesh is None:
        return []
    try:
        report = json.loads(Path(f"{mesh}.meta.json").read_text(encoding="utf-8")).get("interchange_report", {})
    except (OSError, ValueError, AttributeError):
        return []
    missing = [str(row) for row in (report.get("missing_textures") or ()) if str(row).strip()] if isinstance(report, dict) else []
    if not missing:
        return []
    lines = [f"Textures not included: {len(missing):,} (the model shows untextured where they apply)"]
    lines.extend(f"Missing texture: {row}" for row in missing[:limit])
    if len(missing) > limit:
        lines.append(f"... {len(missing) - limit:,} more missing texture(s)")
    return lines
