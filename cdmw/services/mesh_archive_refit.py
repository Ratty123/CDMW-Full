"""Keep archive Refit assets separate while editing their geometry together."""

from __future__ import annotations

from dataclasses import asdict, replace
import copy
import hashlib
from pathlib import Path
from types import SimpleNamespace

from cdmw.core.filesystem import filesystem_path, resolve_logical_path
from cdmw.domain.archives.filters import archive_entry_game_root
from cdmw.domain.mesh.export_validation import MeshExportValidationReport
from cdmw.domain.mesh.operations import mesh_edit_operations_from_dicts
from cdmw.domain.mesh.replacement import PART_ID_ATTRIBUTE, bound_part_indices
from cdmw.modding.mesh_edit_ops import refresh_mesh_totals
from cdmw.modding.mesh_neutral_appearance import NeutralMeshAppearance
from cdmw.services.mesh_asset_context import (
    MeshAsset as ArchiveRefitAsset, MeshAssetContext as ArchiveRefitContext, is_item_set,
)
from cdmw.services.mesh_service_state import MeshExportSnapshot


class ArchiveRefitPreviewLease:
    """Share one cache lease across shadow, authoritative and history snapshots."""

    def __init__(self, context, archive_dependencies=None):
        self.lease = context.material_package_lease
        self.archive_dependencies = archive_dependencies

    def __deepcopy__(self, _memo):
        return self

    def __del__(self):
        try:
            if self.lease is not None:
                self.lease.release()
        except Exception:
            pass


def _clone(mesh):
    from cdmw.services.mesh_service import _clone_mesh_for_service_native_snapshot

    return _clone_mesh_for_service_native_snapshot(
        mesh, "session.archive_refit", "Archive Refit native mesh snapshot failed"
    )


def transform_archive_refit_mesh(mesh, context, *, to_neutral):
    """Convert each asset with its own palette; retain combined Part/LOD aliases."""
    if is_item_set(context):
        from cdmw.services.mesh_item_set_editing import transform_item_set_mesh
        return transform_item_set_mesh(mesh, context, to_neutral=to_neutral)
    indices = [index for asset in context.assets for index in asset.part_indices]
    if sorted(indices) != list(range(len(mesh.submeshes))):
        raise ValueError("Archive Refit Part identities changed; undo the Part addition or removal")
    result = _clone(mesh)
    for asset_index, asset in enumerate(context.assets):
        appearance = asset.neutral_appearance
        if appearance is None:
            continue
        subset = copy.copy(result)
        subset.submeshes = [result.submeshes[index] for index in asset.part_indices]
        # The combined document retains the primary asset's additional LODs.
        # Incoming assets contribute only their editable Parts.
        subset.lod_levels = [subset.submeshes, *(result.lod_levels[1:] if asset_index == 0 else ())]
        converted = (appearance.to_neutral(subset) if to_neutral
                     else appearance.to_source(subset, asset.source.mesh))
        for original_level, converted_level in zip(subset.lod_levels, converted.lod_levels, strict=True):
            for original, part in zip(original_level, converted_level, strict=True):
                for channel in ("vertices", "normals", "tangents", "tangent_signs"):
                    if hasattr(part, channel):
                        setattr(original, channel, getattr(part, channel))
    refresh_mesh_totals(result)
    return result


def refit_replacement_garment(context):
    """The garment whose output settings apply to just its own part indices."""
    if isinstance(context, ArchiveRefitContext) and context.assets and not is_item_set(context):
        primary = context.assets[0]
        if primary.source.replacement_state is not None:
            return primary
    return None


def _check_replacement_source(source, entry):
    from cdmw.services.mesh_replacement_import import archive_location

    state = source.replacement_state
    if (state.neutral_coordinates or state.base_sha256 != hashlib.sha256(source.original_data).hexdigest()
            or state.target_path.replace("\\", "/").casefold() != entry.path.replace("\\", "/").casefold()
            or state.target_location is not None and state.target_location != archive_location(entry)):
        raise ValueError("Replacement output target no longer matches the captured archive identity.")
    bound_part_indices(source.mesh, state)


def append_archive_refit(current, primary_entry, incoming, entry, role, preview_lease=None,
                         *, primary_source=None, primary_appearance=None, incoming_appearance=None):
    if is_item_set(current.archive_refit_context):
        if role != "body":
            raise ValueError("Open one piece separately before loading a Refit source")
        # A worn set takes a body so every piece can be fitted (and ported) together.
        from cdmw.services.mesh_item_set_editing import append_item_set_body

        return append_item_set_body(current, incoming, entry, preview_lease, incoming_appearance=incoming_appearance)
    if role not in {"body", "armor"}:
        raise ValueError("Archive Refit role must be body or armor")
    from cdmw.services.mesh_refit_body_sources import is_reference_body_entry

    if is_reference_body_entry(entry) and role != "body":
        raise ValueError("A DMM or local body can only be loaded as the body")
    if current.texture_resources or incoming.texture_resources:
        raise ValueError("Finish texture edits before loading an archive Refit mesh")
    context = current.archive_refit_context
    assets = context.assets if isinstance(context, ArchiveRefitContext) else (
        ArchiveRefitAsset(copy.copy(primary_entry), replace(primary_source or current, archive_refit_context=None),
                          tuple(range(len(current.mesh.submeshes))), "loaded",
                          neutral_appearance=primary_appearance),
    )
    source_paths = {str(asset.entry.path).replace("\\", "/").casefold() for asset in assets}
    if str(entry.path).replace("\\", "/").casefold() in source_paths:
        raise ValueError("This archive mesh is already loaded; select its Parts instead")
    if not incoming.original_data or not incoming.mesh.submeshes:
        raise ValueError("Archive Refit needs a parsed game asset with original source bytes")
    # Base and DLC groups (0009 beside dlc/dlc_01/0009) share one install. A DMM or
    # local body is a staged, reference-only copy that Build Mod never writes.
    if not is_reference_body_entry(entry) and archive_entry_game_root(primary_entry) != archive_entry_game_root(entry):
        raise ValueError("Archive Refit assets must belong to the same loaded game archive root")
    for source in (primary_source or current, incoming) if context is None else (incoming,):
        if source.replacement_state is not None:
            if source is incoming or role != "body" or source.hair_state is not None:
                raise ValueError("Only the loaded garment can carry a replacement into Archive Refit.")
            # A replacement has its own topology. Its writer validates the
            # captured target and bindings, then Refit freezes this part table.
            _check_replacement_source(source, primary_entry)
            continue
        base = source.base_mesh
        if base is None or len(base.submeshes) != len(source.mesh.submeshes) or any(
            len(original.vertices) != len(edited.vertices) or original.faces != edited.faces
            for original, edited in zip(base.submeshes, source.mesh.submeshes, strict=True)
        ):
            raise ValueError("Archive Refit requires the original mesh topology; undo topology changes before loading")
    combined = _clone(current.mesh)
    imported = (incoming_appearance.to_neutral(incoming.mesh) if incoming_appearance is not None
                else _clone(incoming.mesh))
    first = len(combined.submeshes)
    combined.submeshes.extend(imported.submeshes)
    combined.has_bones = combined.has_bones or imported.has_bones
    combined.has_uvs = combined.has_uvs or imported.has_uvs
    refresh_mesh_totals(combined)
    indices = tuple(range(first, len(combined.submeshes)))
    return combined, ArchiveRefitContext((*assets, ArchiveRefitAsset(
        copy.copy(entry), replace(incoming, archive_refit_context=None), indices, role, preview_lease,
        incoming_appearance,
    )), neutral_coordinates=bool(
        (context is not None and context.neutral_coordinates)
        or primary_appearance is not None or incoming_appearance is not None
    ), refit_extensions=tuple(getattr(context, "refit_extensions", ()) or ())), indices


def archive_refit_body_assets(context, morph_state=None):
    """Return the assets that only supply the body Fit follows.

    A body chosen with Load body, or a file whose Parts are all the Fit driver,
    is a reference for an outfit mod rather than part of it. A file that also
    holds bound garment Parts is never one.
    """
    if not isinstance(context, ArchiveRefitContext):
        return ()
    if is_item_set(context):
        from cdmw.services.mesh_item_set_editing import item_set_body_assets

        return item_set_body_assets(context)
    drivers = set(getattr(morph_state, "driver_submesh_indices", ()) or ())
    garments = set(getattr(getattr(morph_state, "refit", None), "garment_submesh_indices", ()) or ())
    return tuple(
        asset for asset in context.assets
        if not garments.intersection(asset.part_indices)
        and (asset.role == "body" or (drivers and drivers.issuperset(asset.part_indices)))
    )


def archive_refit_snapshots(snapshot):
    return _archive_refit_snapshots(snapshot, clone_geometry=True)


def _archive_refit_snapshots(snapshot, *, clone_geometry):
    context = snapshot.archive_refit_context
    if is_item_set(context):
        from cdmw.services.mesh_item_set_editing import item_set_snapshots
        return item_set_snapshots(snapshot)
    if not isinstance(context, ArchiveRefitContext):
        raise ValueError("Archive Refit asset identities are unavailable")
    all_indices = [index for asset in context.assets for index in asset.part_indices]
    if sorted(all_indices) != list(range(len(snapshot.mesh.submeshes))):
        raise ValueError("Archive Refit Part identities changed; undo the Part addition or removal")
    result = []
    if context.neutral_coordinates:
        edited = transform_archive_refit_mesh(snapshot.mesh, context, to_neutral=False)
    else:
        edited = _clone(snapshot.mesh) if clone_geometry else snapshot.mesh
    for asset in context.assets:
        if clone_geometry:
            mesh = _clone(asset.source.mesh)
        else:
            # Export validation only reads the channels. Keep independent Part
            # records and source provenance without copying all their vertices.
            mesh = copy.copy(asset.source.mesh)
            parts_by_id = {id(part): copy.copy(part) for part in mesh.submeshes}
            mesh.submeshes = [parts_by_id[id(part)] for part in mesh.submeshes]
            mesh.lod_levels = [
                mesh.submeshes if level is asset.source.mesh.submeshes else
                [parts_by_id.get(id(part), part) for part in level]
                for level in mesh.lod_levels
            ]
        parts = [edited.submeshes[index] for index in asset.part_indices]
        if len(parts) != len(mesh.submeshes):
            raise ValueError("Archive Refit Part table no longer matches its source")
        for original, part in zip(mesh.submeshes, parts, strict=True):
            if (asset.source.replacement_state is not None
                    and getattr(original, PART_ID_ATTRIBUTE, None) != getattr(part, PART_ID_ATTRIBUTE, None)):
                raise ValueError("Replacement part identities changed. Undo the part operation before exporting.")
            if len(original.vertices) != len(part.vertices) or original.faces != part.faces:
                raise ValueError("Archive Refit preserves each source topology; undo topology edits")
            # The archive parse owns offsets, descriptors, palettes and material identity.
            # Native history/drafts own only the edited channels, never that provenance.
            for channel in ("vertices", "normals", "uvs", "tangents", "tangent_signs", "bone_indices", "bone_weights"):
                if hasattr(part, channel):
                    setattr(original, channel, getattr(part, channel))
        refresh_mesh_totals(mesh)
        # The combined session owns edits made after loading the extra asset.
        # Its Part indices must become source-local indices for the exact writer;
        # retaining only the opening source ledger loses later Fit/viewport edits.
        operations = list(mesh_edit_operations_from_dicts(asset.source.edit_operations))
        local_indices = {combined: local for local, combined in enumerate(asset.part_indices)}
        for operation in mesh_edit_operations_from_dicts(snapshot.edit_operations):
            if operation.lod_index == 0:
                if operation.submesh_index in local_indices:
                    operation = replace(operation, submesh_index=local_indices[operation.submesh_index])
                elif 0 <= operation.submesh_index < len(snapshot.mesh.submeshes):
                    continue
                # Invalid targets still reach the validator; splitting cannot
                # silently discard an unsafe or malformed operation.
            elif asset is not context.assets[0]:
                continue  # Only the primary asset contributes additional LODs.
            if operation not in operations:
                operations.append(operation)
        result.append((asset.entry, replace(
            asset.source, mesh=mesh, mesh_revision=snapshot.mesh_revision,
            native_edit_revision=snapshot.native_edit_revision, archive_refit_context=None,
            edit_operations=tuple(operations),
        )))
    return tuple(result)


def validate_archive_refit(service, snapshot):
    context = snapshot.archive_refit_context
    reports = []
    issues = []
    for asset, (entry, component) in zip(snapshot.archive_refit_context.assets,
                                       _archive_refit_snapshots(snapshot, clone_geometry=False), strict=True):
        if component.rebuild_refused_parts:
            from cdmw.services.mesh_item_set_rebuild import validate_component
            report = validate_component(service, component)
        else:
            report = service.validate_export_snapshot(component)
        reports.append(report)
        part_indices = asset.part_indices
        if is_item_set(context):
            from cdmw.services.mesh_asset_context import ORIGIN_ATTRIBUTE
            part_indices = tuple(next((index for index, part in enumerate(snapshot.mesh.submeshes)
                                       if getattr(part, ORIGIN_ATTRIBUTE, None) == asset.source_part_id(source_index)), -1)
                                 for source_index in range(len(asset.source.mesh.submeshes)))
        issues.extend(replace(
            issue, message=f"{entry.path}: {issue.message}",
            submesh_index=(part_indices[issue.submesh_index]
                           if 0 <= issue.submesh_index < len(part_indices) else -1),
        ) for issue in report.issues)
    return MeshExportValidationReport(
        mesh_format=snapshot.mesh.format,
        submesh_count=sum(report.submesh_count for report in reports),
        vertex_count=sum(report.vertex_count for report in reports),
        face_count=sum(report.face_count for report in reports),
        issues=tuple(issues),
        parse_confidence=(reports[0].parse_confidence if len({report.parse_confidence for report in reports}) == 1 else "mixed"),
        no_op_roundtrip_status=("passed" if all(report.no_op_roundtrip_status.casefold() in {"pass", "passed"} for report in reports) else "blocked"),
        no_op_byte_identical=all(report.no_op_byte_identical for report in reports),
    )


def archive_refit_candidate_snapshot(session, mesh, context):
    """Only the combined geometry and identities are consumed by the splitter."""
    return MeshExportSnapshot(
        session_id=session.session_id, mesh_revision=session.revision,
        native_edit_revision=session.revision, material_generation=0,
        texture_revisions=(), mesh=mesh, base_mesh=None, original_data=b"",
        edit_operations=tuple(getattr(mesh, "_cdmw_edit_operations", ()) or ()),
        archive_refit_context=context,
    )


def save_archive_refit_context(context, project_root, stop_event, *, generation_dir=None):
    """Persist immutable source bytes once; the layer generation owns the mapping."""
    if context is None:
        return None
    from cdmw.domain.cancellation import raise_if_cancelled
    from cdmw.services.mesh_item_set_physics import save_item_set_physics
    from cdmw.services.atomic_file_service import atomic_write_bytes
    from cdmw.services.mesh_replacement_draft import save_replacement_state

    garment = refit_replacement_garment(context)
    replacement = garment.source.replacement_state if garment is not None else None
    assets = []
    for asset in context.assets:
        raise_if_cancelled(stop_event, "Archive Refit draft save cancelled")
        digest = hashlib.sha256(asset.source.original_data).hexdigest()
        relative = f"archive-refit-sources/{digest}.bin"
        path = project_root / relative
        filesystem_path(path.parent).mkdir(parents=True, exist_ok=True)
        if not filesystem_path(path).exists():
            atomic_write_bytes(path, asset.source.original_data)
        elif filesystem_path(path).stat().st_size != len(asset.source.original_data) or hashlib.sha256(filesystem_path(path).read_bytes()).hexdigest() != digest:
            raise ValueError("Archive Refit draft source checksum failed")
        entry = asset.entry
        reference = {}
        if _is_reference_body(entry):
            from cdmw.services.mesh_refit_body_sources import REFERENCE_NOTE_PREFIX
            reference["reference_only"] = True
            if str(entry.prepared_note or "").startswith(REFERENCE_NOTE_PREFIX):
                reference["prepared_note"] = entry.prepared_note
        assets.append({
            "entry": {"path": entry.path, "pamt_path": str(entry.pamt_path), "paz_file": str(entry.paz_file),
                      "offset": entry.offset, "comp_size": entry.comp_size, "orig_size": entry.orig_size,
                      "flags": entry.flags, "paz_index": entry.paz_index,
                      **reference,
                      **({"local_source_path": str(entry.local_source_path)} if getattr(entry, "local_source_path", None) else {})},
            "source": relative, "sha256": digest, "size": len(asset.source.original_data),
            "parts": list(asset.part_indices), "role": asset.role,
            "skeleton_bone_count": asset.source.skeleton_bone_count,
            **({"source_bones": [asdict(bone) for bone in getattr(
                getattr(asset.source.mesh, "interchange_skeleton", None), "bones", ())]}
               if is_item_set(context) or asset is garment else {}),
            **({"neutral_appearance": {"version": 1, **asdict(asset.neutral_appearance)}}
               if asset.neutral_appearance is not None else {}),
        })
    # Older readers must reject this generation instead of discarding the
    # garment's replacement, including its material files and excluded parts.
    return {"format": ("cdmw_item_set_v1" if is_item_set(context) else
                       "cdmw_archive_refit_v3" if replacement is not None else "cdmw_archive_refit_v2"),
            "assets": assets,
            **({"garment_replacement": save_replacement_state(
                replacement, project_root, generation_dir or project_root, stop_event)}
               if replacement is not None else {}),
            "coordinates": "neutral" if context.neutral_coordinates else "source",
            **({"source_identity": context.draft_identity, "excluded_parts": sorted(context.excluded_part_ids)}
               if is_item_set(context) else {}),
            **({"material_colours": [{"asset": asset, "material": material, "colours": dict(colours)}
                                     for asset, material, colours in context.material_colours],
                "emissions": [{"asset": asset, "material": material, "emission": choice.to_dict()}
                              for asset, material, choice in context.emissions],
                "material_colour_files": [_save_colour_file(asset, entry, data, project_root)
                                          for asset, entry, data in context.material_colour_files]}
               if is_item_set(context) and (context.material_colours or context.emissions) else {}),
            **({"physics_rules": save_item_set_physics(context)} if context.physics_rules else {}),
            **({"refit_extensions": {key: value for key, value in context.refit_extensions}}
               if getattr(context, "refit_extensions", ()) else {})}


def _is_reference_body(entry):
    from cdmw.services.mesh_refit_body_sources import is_reference_body_entry

    return is_reference_body_entry(entry)


def _entry_payload(entry):
    return {"path": entry.path, "pamt_path": str(entry.pamt_path), "paz_file": str(entry.paz_file),
            "offset": entry.offset, "comp_size": entry.comp_size, "orig_size": entry.orig_size,
            "flags": entry.flags, "paz_index": entry.paz_index}


def _save_colour_file(asset, entry, data, project_root):
    from cdmw.services.atomic_file_service import atomic_write_bytes
    digest = hashlib.sha256(data).hexdigest()
    relative = f"archive-refit-sources/{digest}.bin"
    path = project_root / relative
    filesystem_path(path.parent).mkdir(parents=True, exist_ok=True)
    if not filesystem_path(path).exists():
        atomic_write_bytes(path, data)
    return {"asset": asset, "entry": _entry_payload(entry), "source": relative, "sha256": digest, "size": len(data)}


def _load_colour_files(rows, context, project_root):
    from cdmw.models import ArchiveEntry
    if not isinstance(rows, list) or len(rows) > len(context.assets):
        raise ValueError("Item set draft has invalid material files")
    assets = {asset.asset_id for asset in context.assets}
    result = []
    for row in rows:
        path = resolve_logical_path(project_root / str(row["source"]), strict=True)
        if row.get("asset") not in assets or not path.is_relative_to(project_root.resolve()):
            raise ValueError("Item set draft material file is unavailable or outside the project")
        data = filesystem_path(path).read_bytes()
        if len(data) != int(row["size"]) or len(data) > 16 * 1024 * 1024 or hashlib.sha256(data).hexdigest() != row["sha256"]:
            raise ValueError("Item set draft material file checksum failed")
        raw_entry = dict(row["entry"])
        raw_entry["pamt_path"] = Path(raw_entry["pamt_path"])
        raw_entry["paz_file"] = Path(raw_entry["paz_file"])
        result.append((row["asset"], ArchiveEntry(**raw_entry), data))
    return tuple(result)


def load_archive_refit_context(payload, project_root, *, restored_mesh=None):
    if payload is None:
        return None
    from cdmw.models import ArchiveEntry
    from cdmw.services.mesh_service import MeshService

    if not isinstance(payload, dict) or payload.get("format") not in {
        "cdmw_archive_refit_v1", "cdmw_archive_refit_v2", "cdmw_archive_refit_v3", "cdmw_item_set_v1",
    }:
        raise ValueError("Unsupported archive Refit draft format")
    replacement = None
    if payload["format"] == "cdmw_archive_refit_v3":
        from cdmw.services.mesh_replacement_draft import load_replacement_state
        replacement = load_replacement_state(payload.get("garment_replacement"), project_root)
        if replacement is None or restored_mesh is None:
            raise ValueError("Archive Refit draft is missing its garment replacement or mesh.")
    elif "garment_replacement" in payload:
        raise ValueError("Unsupported archive Refit draft format")
    coordinates = payload.get("coordinates", "source")
    if coordinates not in {"source", "neutral"}:
        raise ValueError("Unsupported archive Refit coordinate space")
    assets = []
    service = MeshService()
    for item in payload["assets"]:
        path = resolve_logical_path(project_root / str(item["source"]), strict=True)
        if not path.is_relative_to(project_root.resolve()) or filesystem_path(path).stat().st_size != int(item["size"]):
            raise ValueError("Archive Refit draft source is unavailable or outside the project")
        if not 0 < filesystem_path(path).stat().st_size <= 256 * 1024 * 1024:
            raise ValueError("Archive Refit draft source size is invalid")
        data = filesystem_path(path).read_bytes()
        if hashlib.sha256(data).hexdigest() != item["sha256"]:
            raise ValueError("Archive Refit draft source checksum failed")
        raw_entry = dict(item["entry"])
        raw_entry["pamt_path"] = Path(raw_entry["pamt_path"])
        raw_entry["paz_file"] = Path(raw_entry["paz_file"])
        if raw_entry.get("local_source_path"):
            raw_entry["local_source_path"] = Path(raw_entry["local_source_path"])
        if "prepared_note" in raw_entry:
            from cdmw.services.mesh_refit_body_sources import REFERENCE_NOTE_PREFIX
            if not str(raw_entry["prepared_note"]).startswith(REFERENCE_NOTE_PREFIX):
                raise ValueError("Archive Refit draft has an unknown source note")
            raw_entry["reference_only"] = True
        entry = ArchiveEntry(**raw_entry)
        mesh = service.load_mesh_bytes(data, entry.path, run_roundtrip=True)
        session_id = service.open_edit_session(mesh, load_layer_project=False).session_id
        try:
            source = service.capture_export_snapshot(session_id)
            source = replace(source, skeleton_bone_count=max(0, int(item["skeleton_bone_count"])))
        finally:
            service.close_edit_session(session_id, force_without_saving=True)
        if replacement is not None and not assets:
            # The PAC owns the original records and lower LODs. Only the
            # checked generation holds the garment's imported LOD0 topology.
            count = len(replacement.parts)
            if (item["role"] != "loaded" or item["parts"] != list(range(count))
                    or len(restored_mesh.submeshes) <= count or len(source.mesh.submeshes) != count):
                raise ValueError("Archive Refit draft lost its garment part mapping.")
            source.mesh.submeshes = copy.deepcopy(restored_mesh.submeshes[:count])
            if source.mesh.lod_levels:
                source.mesh.lod_levels[0] = source.mesh.submeshes
            refresh_mesh_totals(source.mesh)
            source = replace(source, replacement_state=replacement, rebuild_refused_parts=False)
            _check_replacement_source(source, entry)
        if (payload["format"] == "cdmw_item_set_v1" or source.replacement_state is not None) and item.get("source_bones"):
            import math
            from cdmw.modding.skeleton_parser import Bone, Skeleton
            rows = item["source_bones"]
            if not isinstance(rows, list) or len(rows) > 4096:
                raise ValueError("Item set draft rig exceeds the bone limit")
            bones = [Bone(**row) for row in rows]
            if any(type(bone.index) is not int or not 0 <= bone.index < len(bones)
                   or not isinstance(bone.name, str) or len(bone.name) > 512
                   or any(not math.isfinite(value) for value in (*bone.position, *bone.bind_matrix))
                   for bone in bones) or len({bone.index for bone in bones}) != len(bones):
                raise ValueError("Item set draft has invalid source rig metadata")
            source.mesh.interchange_skeleton = Skeleton(bones=bones, bone_count=len(bones))
        appearance = None
        if "neutral_appearance" in item:
            from cdmw.modding.mesh_importer import _load_obj_neutral_appearance
            try:
                appearance = _load_obj_neutral_appearance(item["neutral_appearance"])
            except ValueError as exc:
                raise ValueError(f"Archive Refit draft neutral appearance is invalid: {exc}") from exc
        assets.append(ArchiveRefitAsset(entry, source, tuple(int(i) for i in item["parts"]), str(item["role"]),
                                       neutral_appearance=appearance))
    if not assets:
        raise ValueError("Archive Refit draft contains no asset identities")
    context = ArchiveRefitContext(tuple(assets), neutral_coordinates=coordinates == "neutral",
        workflow="item_set" if payload["format"] == "cdmw_item_set_v1" else "refit",
        excluded_part_ids=frozenset(str(value) for value in payload.get("excluded_parts", ())))
    if "material_colours" in payload or "emissions" in payload:
        from cdmw.services.mesh_material_colours import load_item_set_colours, load_item_set_emissions
        context = replace(context, material_colours=load_item_set_colours(payload.get("material_colours", []), context),
                          emissions=load_item_set_emissions(payload.get("emissions", []), context),
                          material_colour_files=_load_colour_files(payload.get("material_colour_files", []), context,
                                                                   Path(project_root)))
    if "physics_rules" in payload:
        from cdmw.services.mesh_item_set_physics import load_item_set_physics
        context = replace(context, physics_rules=load_item_set_physics(payload["physics_rules"], context))
    if is_item_set(context) and context.draft_identity != payload.get("source_identity"):
        raise ValueError("Item set draft source identity does not match its files")
    if "refit_extensions" in payload:
        from cdmw.services.mesh_refit_extensions import validated_refit_extensions

        context = replace(context, refit_extensions=validated_refit_extensions(payload["refit_extensions"]))
    return context


_MAX_REFIT_MATERIAL_BYTES = 512 * 1024 * 1024


_PREVIEW_CORE_MATERIAL_FILE_KEYS = frozenset(
    {
        "diffuse_source",
        "normal_source",
        "material_source",
        "height_source",
        "mask_source",
        "detail_mask_source",
        "source_path",
        "resolved_source_path",
    }
)


def _material_path_fields(
    value,
    *,
    in_preview_core_source: bool = False,
    include_preview_core: bool = True,
):
    """Visit local image paths, retaining archive names and material identity."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "preview_core_material_source" and not include_preview_core:
                continue
            if in_preview_core_source and key == "package":
                continue
            if isinstance(item, str) and item and Path(item).is_absolute() and (
                key == "texture"
                or key == "source_dds_path"
                or ("texture" in key and key.endswith("_path"))
                or (
                    in_preview_core_source
                    and (
                        key in _PREVIEW_CORE_MATERIAL_FILE_KEYS
                        or (key == "source" and Path(item).suffix.casefold() == ".dds")
                    )
                )
            ):
                yield value, key, item
            elif isinstance(item, (dict, list, tuple)):
                child_preview_core = in_preview_core_source or key == "preview_core_material_source"
                yield from _material_path_fields(
                    item,
                    in_preview_core_source=child_preview_core,
                    include_preview_core=include_preview_core,
                )
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _material_path_fields(
                item,
                in_preview_core_source=in_preview_core_source,
                include_preview_core=include_preview_core,
            )


def _material_file_hash(path, stop_event=None):
    from cdmw.domain.cancellation import raise_if_cancelled

    digest = hashlib.sha256()
    with filesystem_path(path).open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            if stop_event is not None:
                raise_if_cancelled(stop_event, "Archive Refit material copy cancelled")
            digest.update(chunk)
    return digest.hexdigest()


def save_archive_refit_materials(snapshot, project_root, stop_event):
    """Own DDS and decoded layer images before publishing the draft generation."""
    from cdmw.core.temp_cache import app_temp_cache_use
    from cdmw.domain.cancellation import raise_if_cancelled
    from cdmw.services.atomic_file_service import atomic_copy_file

    root = Path(project_root).resolve()
    files, owned = {}, set()
    total = 0
    for item in snapshot["submeshes"]:
        for _container, _key, value in _material_path_fields(item.get("metadata", {})):
            if value in files:
                continue
            raise_if_cancelled(stop_event, "Archive Refit material copy cancelled")
            source = Path(value)
            with app_temp_cache_use(source):
                if not filesystem_path(source).is_file():
                    raise ValueError(f"Archive Refit draft material is missing: {source.name}. Reopen its source mesh to reload textures.")
                source_stat = filesystem_path(source).stat()
                size = source_stat.st_size
                if not 0 < size <= _MAX_REFIT_MATERIAL_BYTES:
                    raise ValueError("Archive Refit draft material size is invalid")
                digest = _material_file_hash(source, stop_event)
                # Keep filenames: material interpretation can depend on their suffixes.
                destination = (root / "archive-refit-materials" / digest / source.name).resolve()
                if not destination.is_relative_to(root):
                    raise ValueError("Archive Refit draft material path escapes the project")
                if destination not in owned:
                    total += size
                    if total > _MAX_REFIT_MATERIAL_BYTES:
                        raise ValueError("Archive Refit draft materials exceed the 512 MiB limit")
                    owned.add(destination)
                    if not filesystem_path(destination).exists():
                        filesystem_path(destination.parent).mkdir(parents=True, exist_ok=True)
                        atomic_copy_file(source, destination)
                    if filesystem_path(destination).stat().st_size != size or _material_file_hash(destination, stop_event) != digest:
                        raise ValueError("Archive Refit draft material checksum failed")
            files[value] = {
                "path": destination.relative_to(root).as_posix(), "size": size, "sha256": digest,
                "source_mtime_ns": source_stat.st_mtime_ns,
            }
    return {"version": 2, "files": files}


def _snapshot_material_part(metadata):
    """Expose the snapshot's JSON material fields to the same checks as a live part."""
    part = SimpleNamespace(**(metadata.get("extra_attrs") or {}))
    part.material = metadata.get("material", "")
    part.texture = metadata.get("texture", "")
    return part


def load_archive_refit_materials(snapshot, payload, project_root, stop_event=None):
    """Rebase image bindings only after every owned material file verifies."""
    from cdmw.services.mesh_preview_material_source import (
        _binding_signature, unedited_preview_core_material_source,
    )

    if payload is None:  # Earlier drafts retain their original cache references.
        return
    if (
        not isinstance(payload, dict)
        or payload.get("version") not in {1, 2}
        or not isinstance(payload.get("files"), dict)
    ):
        raise ValueError("Unsupported Archive Refit draft material record")
    root = Path(project_root).resolve()
    resolved, owned, saved_file_stats = {}, {}, {}
    total = 0
    for value, descriptor in payload["files"].items():
        if (
            not isinstance(descriptor, dict)
            or not {"path", "size", "sha256"} <= descriptor.keys()
            or ("source_mtime_ns" in descriptor and type(descriptor["source_mtime_ns"]) is not int)
        ):
            raise ValueError("Invalid Archive Refit draft material descriptor")
        path = (root / str(descriptor["path"])).resolve()
        size = descriptor["size"]
        if type(size) is not int:
            raise ValueError("Archive Refit draft material size is invalid")
        if not path.is_relative_to(root) or not 0 < size <= _MAX_REFIT_MATERIAL_BYTES:
            raise ValueError("Archive Refit draft material path or size is invalid")
        if path not in owned:
            total += size
            if total > _MAX_REFIT_MATERIAL_BYTES:
                raise ValueError("Archive Refit draft materials exceed the 512 MiB limit")
            owned[path] = (filesystem_path(path).stat().st_size, _material_file_hash(path, stop_event))
        if owned[path] != (size, descriptor["sha256"]):
            raise ValueError("Archive Refit draft material checksum failed")
        if "source_mtime_ns" in descriptor:
            saved_file_stats[value] = (size, descriptor["source_mtime_ns"])
        resolved[value] = str(path)
    include_preview_core = int(payload["version"]) >= 2
    bindings = [
        field
        for item in snapshot["submeshes"]
        for field in _material_path_fields(
            item.get("metadata", {}),
            include_preview_core=include_preview_core,
        )
    ]
    if any(value not in resolved for _container, _key, value in bindings):
        raise ValueError("Archive Refit draft omitted a material file")
    # Paths and mtimes belong to the binding signature. Check the original inputs
    # before moving them so an edited tint, map or parameter cannot revive a stale
    # layer graph. Earlier v2 drafts can still verify against a surviving cache.
    unchanged = []
    if include_preview_core:
        for item in snapshot["submeshes"]:
            metadata = item.get("metadata", {})
            source = unedited_preview_core_material_source(
                _snapshot_material_part(metadata), saved_file_stats=saved_file_stats,
            )
            if source is not None:
                unchanged.append((metadata, source))
    for container, key, value in bindings:
        container[key] = resolved[value]
    for metadata, source in unchanged:
        source["binding_signature"] = _binding_signature(_snapshot_material_part(metadata))
        source["binding_signature_version"] = 2


def archive_refit_material_warning(mesh):
    """Expose missing files in older drafts even if another part is textured."""
    from cdmw.modding.mesh_native_snapshot_codec import _submesh_snapshot_metadata

    missing = {Path(value).name for part in mesh.submeshes
               for _container, _key, value in _material_path_fields(_submesh_snapshot_metadata(part))
               if not filesystem_path(value).is_file()}
    if not missing:
        return ""
    names = ", ".join(sorted(missing))[:160]
    return f"Some Archive Refit material files are missing ({names}). Reopen the source meshes to reload textures."
