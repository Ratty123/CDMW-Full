"""Shared authored-skin preflight. Preparation owns copies; no donor fallback."""

import copy
import hashlib
from dataclasses import replace
from types import SimpleNamespace

from cdmw.domain.mesh.skin_policy import SkinningChoice, SkinningPartReport
from cdmw.modding.mesh_parser import parse_pac, _decode_pac_skin_influences, resolve_pac_bone_palette
from cdmw.modding.mesh_skinning import pack_pac_skin_weights
from cdmw.modding.mesh_totals import refresh_mesh_totals
from cdmw.services.mesh_companion_rig import name_companion_rig
from cdmw.services.mesh_replacement_skinning import RestPoses, retain_imported_skinning
from cdmw.services.mesh_skin_import_policy import (
    clear_authored_skin, over_capacity_vertices, place_for_transfer, reduce_part,
)


def has_authored_skin(mesh):
    return any(
        part.interchange_skin or any(part.bone_indices) or any(part.bone_weights)
        for part in mesh.submeshes
    )


def _submesh_has_weights(part) -> bool:
    return bool(part.interchange_skin or any(part.bone_indices) or any(part.bone_weights))


def _palette_covers_mesh(mesh, palette) -> bool:
    if not palette:
        return False
    limit = len(palette)
    for part in mesh.submeshes:
        for row in part.bone_indices:
            for slot in row:
                if type(slot) is not int or not 0 <= slot < limit:
                    return False
    return True


def _path_names_conflicting_player_rig(virtual_path: str, target_pab_path: str) -> bool:
    from pathlib import PurePosixPath
    from cdmw.modding.skeleton_parser import FALLBACK_PLAYER_PAB_BASENAMES, iter_pab_candidate_basenames

    explicit = {
        name
        for name in iter_pab_candidate_basenames(virtual_path)
        if name in FALLBACK_PLAYER_PAB_BASENAMES and name != "identityskeleton.pab"
    }
    return bool(explicit) and PurePosixPath(rig_path(target_pab_path)).name not in explicit


_SIDECAR_MESH_ATTRS = (
    "_cdmw_obj_sidecar_payload",
    "_cdmw_obj_sidecar_present",
    "_cdmw_imported_from_obj",
    "_cdmw_edit_operations",
    "_cdmw_sidecar_source_asset_hash",
    "_cdmw_sidecar_source_asset_size",
)


def _clear_foreign_pac_donor_metadata(mesh) -> None:
    for attr in _SIDECAR_MESH_ATTRS:
        if hasattr(mesh, attr):
            delattr(mesh, attr)
    for part in getattr(mesh, "submeshes", ()) or ():
        part.source_vertex_offsets = []
        part.source_vertex_map = []
        part.source_vertex_map_authority = ""
        part.source_bone_palette = ()
        part.source_skin_weight_layout = ""
        part.source_descriptor_offset = -1
        part.source_index_offset = -1
        part.source_index_count = 0
        part.source_vertex_stride = 0
        for attr in ("_cdmw_verified_skin_mapping", "_cdmw_skin_weights_changed", "_cdmw_source_palette_size"):
            if hasattr(part, attr):
                delattr(part, attr)


def _has_foreign_donor_metadata(mesh) -> bool:
    if getattr(mesh, "_cdmw_obj_sidecar_present", False):
        return True
    return any(
        getattr(part, "source_vertex_offsets", None)
        or getattr(part, "source_vertex_map", None)
        or getattr(part, "source_vertex_map_authority", "")
        or getattr(part, "source_bone_palette", None)
        or getattr(part, "source_skin_weight_layout", "")
        for part in (getattr(mesh, "submeshes", ()) or ())
    )


def _target_is_rigid_single_slot(mesh) -> bool:
    return bool(mesh.submeshes) and all(
        len(part.bone_indices) == len(part.vertices)
        and len(part.bone_weights) == len(part.vertices)
        and all(
            tuple((index, weight) for index, weight in zip(indices, weights) if weight > 0) == ((0, 1.0),)
            for indices, weights in zip(part.bone_indices, part.bone_weights)
        )
        for part in mesh.submeshes
    )


def _template_is_static_or_rigid(
    target_data: bytes,
    target_path: str,
    *,
    attachment_prefab_data: bytes = b"",
) -> bool:
    from cdmw.modding.mesh_parser import (
        _pac_embeds_bones,
        decoded_pac_bone_palette,
        pac_bone_palette_candidates,
        parse_mesh,
    )
    from cdmw.modding.skeleton_writer import pab_bone_name_hash
    from cdmw.services.new_item_variants import _has_exact_socket_attachment

    if not target_data:
        return False
    if attachment_prefab_data and _has_exact_socket_attachment(attachment_prefab_data, target_path):
        return True
    try:
        target_mesh = parse_mesh(target_data, target_path)
    except Exception:  # noqa: BLE001 - unreadable template stays fail-closed
        return False
    if not target_mesh.submeshes:
        return False
    if not any(any(part.bone_weights) for part in target_mesh.submeshes):
        return True
    if str(getattr(target_mesh, "format", "") or "").casefold() != "pac":
        return False
    if not _target_is_rigid_single_slot(target_mesh):
        return False
    if _pac_embeds_bones(target_data):
        return True
    decoded = decoded_pac_bone_palette(target_data)
    if decoded == (pab_bone_name_hash("B_Weapon_0001"),):
        return True
    return not decoded and not pac_bone_palette_candidates(target_data)


def _clone_mesh_for_skin_preflight(mesh):
    from cdmw.modding.mesh_deformer import copy_extra_submesh_attrs

    working = replace(mesh, submeshes=[])
    for part in mesh.submeshes:
        cloned = replace(
            part,
            bone_indices=list(part.bone_indices),
            bone_weights=list(part.bone_weights),
        )
        copy_extra_submesh_attrs(part, cloned)
        if not any(cloned.bone_indices) and not any(cloned.bone_weights):
            cloned.bone_indices = []
            cloned.bone_weights = []
        working.submeshes.append(cloned)
    _clear_foreign_pac_donor_metadata(working)
    return working


def _clear_imported_skin_for_static_template(mesh):
    working = _clone_mesh_for_skin_preflight(mesh)
    working.submeshes = [clear_authored_skin(part) for part in working.submeshes]
    working.has_bones = False
    working.interchange_skeleton_edit = None
    working._cdmw_static_template_skin_cleared_notes = (
        "The selected template has no character skeleton (static/rigid attachment); "
        "cleared imported skin weights and imported as static geometry for placement.",
    )
    return working


def attach_pac_import_skin(
    mesh,
    pac_path,
    snapshot,
    target_path,
    *,
    skeleton_edits=(),
    allow_unresolved_for_transfer: bool = False,
    attachment_prefab_data: bytes = b"",
    stop_event=None,
):
    """Resolve a direct ``.pac`` import's skeleton so authored weights keep rig identity."""
    from pathlib import Path, PurePosixPath
    from cdmw.domain.cancellation import raise_if_cancelled
    from cdmw.models import ArchiveEntry
    from cdmw.core.skeleton_resolver import resolve_skeleton_for_model
    from cdmw.modding.mesh_glb_interchange import _source_slot_skins
    from cdmw.modding.mesh_parser import (
        decoded_pac_bone_palette,
        pac_bone_palette_candidates,
        resolve_pac_bone_palette,
    )
    from cdmw.modding.skeleton_parser import parse_pab
    from cdmw.services.local_mesh_source import _index_local_folder, infer_local_mesh_virtual_path

    pac_file = Path(pac_path)
    is_direct_pac = pac_file.suffix.casefold() == ".pac"
    if str(getattr(mesh, "format", "") or "").casefold() != "pac" and not _has_foreign_donor_metadata(mesh):
        return mesh, ()

    working = _clone_mesh_for_skin_preflight(mesh)

    if not is_direct_pac:
        notes_list: list[str] = []
        cleaned_submeshes = []
        cleared_unskinned = False
        for part in working.submeshes:
            has_raw = any(part.bone_indices) or any(part.bone_weights)
            if has_raw and not part.interchange_skin:
                cleaned_submeshes.append(clear_authored_skin(part))
                cleared_unskinned = True
            else:
                cleaned_submeshes.append(part)
        working.submeshes = cleaned_submeshes
        if cleared_unskinned:
            notes_list.append(
                f"{pac_file.name} carried companion PAC weights without a glTF rig; imported without bone weights."
            )
        working.has_bones = has_authored_skin(working)
        return working, tuple(notes_list)

    if not has_authored_skin(working):
        working.has_bones = False
        return working, ()

    is_rigid_single_slot = all(
        len(row) <= 1 and (not row or row[0] == 0)
        for part in working.submeshes
        for row in part.bone_indices
    )
    raise_if_cancelled(stop_event)
    pac_data = pac_file.read_bytes()

    try:
        target_skel, _target_skel_data, target_pab_path, _applied_edit = template_skeleton(
            snapshot, target_path, skeleton_edits=skeleton_edits
        )
    except ValueError as exc:
        if is_rigid_single_slot:
            working.submeshes = [clear_authored_skin(part) for part in working.submeshes]
            working.has_bones = False
            return working, ("Source PAC uses rigid single-slot binding; imported as static geometry for this template.",)
        if "fixed-layout PAB" not in str(exc) and _template_is_static_or_rigid(
            snapshot.payload(target_path), target_path, attachment_prefab_data=attachment_prefab_data
        ):
            working.submeshes = [clear_authored_skin(part) for part in working.submeshes]
            working.has_bones = False
            return working, (
                "The selected template has no character skeleton (static/rigid attachment); "
                "cleared source PAC weights and imported as static geometry for placement.",
            )
        if allow_unresolved_for_transfer:
            working.submeshes = [clear_authored_skin(part) for part in working.submeshes]
            working.has_bones = False
            return working, ("Template has no skeleton; cleared source PAC weights for transfer.",)
        raise ValueError(
            f"{pac_file.name} has skeletal weights, but the selected template has no matching game skeleton."
        )

    virtual_path, inferred_root, inferred_game_path = infer_local_mesh_virtual_path(pac_file)
    scan_root = inferred_root if (inferred_game_path and inferred_root is not None) else pac_file.parent
    pab_by_rel, _pab_by_name = _index_local_folder(scan_root, suffixes=(".pab",), stop_event=stop_event)

    snap_by_path, snap_by_basename = snapshot.archive_index_maps()
    by_path = {key: list(value) for key, value in snap_by_path.items()}
    by_basename = {key: list(value) for key, value in snap_by_basename.items()}
    for rel_key, local_pab in pab_by_rel.items():
        norm_key = rig_path(rel_key)
        local_entry = ArchiveEntry(
            path=norm_key,
            pamt_path=local_pab.parent,
            paz_file=local_pab,
            offset=0,
            comp_size=0,
            orig_size=0,
            flags=0,
            paz_index=0,
            prepared_path=local_pab,
        )
        by_path.setdefault(norm_key, []).insert(0, local_entry)
        by_basename.setdefault(local_pab.name.casefold(), []).insert(0, local_entry)

    edits_by_rig = {rig_path(edit.path): edit for edit in tuple(skeleton_edits or ()) if getattr(edit, "path", "")}

    def read_candidate(candidate_entry):
        raise_if_cancelled(stop_event)
        prepared_local = getattr(candidate_entry, "prepared_path", None)
        if prepared_local is not None and Path(prepared_local).is_file():
            data = Path(prepared_local).read_bytes()
        else:
            data = snapshot.payload(candidate_entry.path)
        edit = edits_by_rig.get(rig_path(candidate_entry.path))
        if edit is not None:
            try:
                data = edit.apply(data).data
            except Exception:  # noqa: BLE001 - invalid edit leaves the base candidate readable
                pass
        return data

    source_entry = ArchiveEntry(
        path=virtual_path,
        pamt_path=pac_file.parent,
        paz_file=pac_file,
        offset=0,
        comp_size=len(pac_data),
        orig_size=len(pac_data),
        flags=0,
        paz_index=0,
    )
    skel_entry, report = resolve_skeleton_for_model(
        source_entry,
        archive_entries_by_normalized_path=by_path,
        archive_entries_by_basename=by_basename,
        pac_data=pac_data,
        read_entry_data=read_candidate,
    )

    source_skel = None
    source_palette = ()
    notes: tuple[str, ...] = ()

    if skel_entry is not None:
        cand_skel = parse_pab(read_candidate(skel_entry), skel_entry.path)
        cand_palette = resolve_pac_bone_palette(pac_data, cand_skel)
        if _palette_covers_mesh(working, cand_palette):
            source_skel = cand_skel
            source_palette = tuple(cand_palette)
            notes = (f"Source PAC skeleton resolved: {skel_entry.path}",)

    if source_skel is None:
        target_palette = resolve_pac_bone_palette(pac_data, target_skel)
        target_rig = rig_path(target_pab_path)
        tied_candidates = {
            rig_path(item.path)
            for item in getattr(report, "candidates", ())
            if getattr(item, "palette_hits", 0) > 0
        }
        top_hits = max(
            (getattr(item, "palette_hits", 0) for item in getattr(report, "candidates", ())),
            default=0,
        )
        top_rigs = {
            rig_path(item.path)
            for item in getattr(report, "candidates", ())
            if getattr(item, "palette_hits", 0) == top_hits and top_hits > 0
        }
        can_use_template_tiebreak = (
            (getattr(report, "confidence", "") == "ambiguous_palette" and target_rig in top_rigs)
            or (skel_entry is None and not tied_candidates)
        )
        if (
            _palette_covers_mesh(working, target_palette)
            and not _path_names_conflicting_player_rig(virtual_path, target_pab_path)
            and can_use_template_tiebreak
        ):
            source_skel = target_skel
            source_palette = tuple(target_palette)
            notes = (
                f"Source PAC bone palette resolved with template skeleton "
                f"({PurePosixPath(target_pab_path).name}). Verify fit and deformation.",
            )

    if source_skel is None:
        if (
            is_rigid_single_slot
            and not pac_bone_palette_candidates(pac_data)
            and decoded_pac_bone_palette(pac_data) is None
        ):
            working.submeshes = [clear_authored_skin(part) for part in working.submeshes]
            working.has_bones = False
            return working, (
                "Source PAC has no embedded bone palette (rigid single-slot binding); imported for placement and transfer.",
            )
        if allow_unresolved_for_transfer:
            working.submeshes = [clear_authored_skin(part) for part in working.submeshes]
            working.has_bones = False
            return working, (
                f"Could not resolve a game skeleton for {pac_file.name}; cleared source weights for template transfer.",
            )
        reason = getattr(report, "reason", "") or "bone palette did not match any loaded .pab skeleton."
        raise ValueError(
            f"Could not resolve a matching game skeleton for {pac_file.name}: {reason} "
            "Open the PAC in Mesh Editor to export a rigged GLB, or import again with Transfer from template."
        )

    skins = _source_slot_skins(working, source_skel, source_palette)
    for part, skin in zip(working.submeshes, skins, strict=True):
        if any(part.bone_indices):
            if not skin:
                raise ValueError(f"{part.name} has weights without their imported rig identity.")
            part.interchange_skin = skin
    working.has_bones = True
    return working, notes


def preflight_imported_skin(mesh, target_data, skeleton, target_path, *, choices=(), stop_event=None,
                            palette_extension_bones=(), body_donor=None, body_path="", body_report=None,
                            transfer_transform=None, appearance=None):
    """Map preserved parts through the existing rig proof; transfer is deliberate.

    ``appearance`` is the PABC shape the template is displayed in. A model whose
    rig rests in that shape is brought back to the bind pose a new item is
    stored in.
    """
    source = copy.deepcopy(mesh)
    captured_hash = hashlib.sha256(target_data).hexdigest()
    if palette_extension_bones:
        from cdmw.modding.pac_palette_extension import extend_pac_palette
        target_data, source.interchange_palette_extension = extend_pac_palette(target_data, skeleton, palette_extension_bones)
        source.interchange_skeleton = skeleton
    target = parse_pac(target_data, target_path)
    target.interchange_skeleton = skeleton
    snapshot = SimpleNamespace(mesh=target, original_data=target_data)
    state = SimpleNamespace(neutral_coordinates=False, neutral_appearance=appearance)
    poses = RestPoses(skeleton, appearance)
    decisions = {choice.part_index: choice for choice in choices}
    if len(decisions) != len(choices) or any(not 0 <= index < len(source.submeshes) for index in decisions):
        raise ValueError("Skinning choices must identify each imported part uniquely.")
    palette = resolve_pac_bone_palette(target_data, skeleton)
    reports = []
    missing_parts = {}
    for index, part in enumerate(source.submeshes):
        from cdmw.domain.cancellation import raise_if_cancelled
        raise_if_cancelled(stop_event)
        authored = bool(part.interchange_skin or part.bone_indices or part.bone_weights)
        choice = decisions.get(index, SkinningChoice(index, "preserve" if authored else "transfer"))
        shown = None
        transfer = choice.policy in {"transfer", "body_transfer"}
        if not transfer and not authored:
            raise ValueError(f"{part.name} has no imported weights to preserve; choose template transfer.")
        report = SkinningPartReport(index, part.name, choice.policy, target_path,
                                    donor_part_names=tuple(p.name for p in target.submeshes),
                                    target_sha256=captured_hash, skeleton_path=skeleton.path)
        if authored:
            skin = part.interchange_skin
            if not skin:
                raise ValueError(f"{part.name} has weights without their imported rig identity.")
            identities = tuple(str(skin["nodes"][joint].get("name", "")) for joint in skin["joints"])
            if len(part.bone_indices) != len(part.vertices) or len(part.bone_weights) != len(part.vertices):
                raise ValueError(f"{part.name} has incomplete imported weight rows.")
            if any(type(joint) is not int or not 0 <= joint < len(identities)
                   for row in part.bone_indices for joint in row):
                raise ValueError(f"{part.name} has an invalid imported joint.")
            required = tuple(sorted({identities[joint] for row in part.bone_indices for joint in row}))
            report = replace(report, required_bones=required)
            if choice.policy == "reduce" or (choice.policy == "fold" and over_capacity_vertices(part, choice.capacity)):
                part, loss = reduce_part(part, choice.capacity, identities)
                report = replace(report, **loss)
            if transfer:
                shown = part
                part, note, carried = place_for_transfer(part, poses)
                shown = place_for_transfer(shown, poses, displayed=True)[0] if carried else None
                if note:
                    report = replace(report, transfer_details=report.transfer_details + (note,))
            else:
                names = {skeleton.bones[bone].name for bone in palette}
                missing = sorted(set(report.required_bones) - names)
                if missing and choice.policy != "fold":
                    missing_parts[part.name] = missing
                    continue
                single = replace(source, submeshes=[part])
                rig_notes = []
                part = retain_imported_skinning(single, snapshot, state, rig_notes,
                                                fold=choice.policy == "fold").submeshes[0]
                if rig_notes:
                    report = replace(report, transfer_details=report.transfer_details + tuple(rig_notes))
                quantization = 0.
                for joints, weights in zip(part.bone_indices, part.bone_weights, strict=True):
                    record = bytearray(40)
                    record[39] = 63
                    pack_pac_skin_weights(record, joints, weights, context=part.name)
                    slots, values = _decode_pac_skin_influences(record, 0)
                    encoded = dict(zip(slots, values))
                    quantization = max(quantization, *(abs(encoded[joint] - weight) for joint, weight in zip(joints, weights)))
                report = replace(report, maximum_quantization_change=quantization)
        if transfer:
            part = clear_authored_skin(part)
            if authored or has_authored_skin(mesh) or index in decisions or choice.donor_parts or choice.policy == "body_transfer":
                # Transfer on the selected surface before any material merge.
                from cdmw.modding.mesh_skinning import ensure_final_target_skin_weights
                from cdmw.modding.static_mesh_runtime_builder import _template_skin_surface, _merge_source_submeshes
                if len(set(choice.donor_parts)) != len(choice.donor_parts) or any(
                        not 0 <= donor < len(target.submeshes) for donor in choice.donor_parts):
                    raise ValueError("The selected template donor parts are invalid.")
                donor = target.submeshes[choice.donor_parts[0] if choice.donor_parts else 0]
                if choice.policy == "body_transfer":
                    if body_donor is None or not body_path:
                        raise ValueError("Choose a verified character body resolved through this target's snapshot.")
                    if choice.donor_parts:
                        raise ValueError("Template part restrictions cannot select a body region.")
                    donor = body_donor
                    metrics = body_report or {}
                    report = replace(report, donor_path=body_path, transfer_details=(
                        f"Donor filtering: {metrics.get('partially_filtered_vertices',0)} partially supported vertices, "
                        f"{metrics.get('unsupported_vertices',0)} unsupported vertices, "
                        f"{metrics.get('excluded_faces',0)} excluded faces; partial loss up to "
                        f"{metrics.get('maximum_partial_removed_mass',0):.2%}, normalization change "
                        f"{metrics.get('maximum_renormalization_change',0):.2%}.",))
                elif choice.donor_parts:
                    surface = _merge_source_submeshes([target.submeshes[i] for i in choice.donor_parts], donor)
                    donor = replace(donor, vertices=surface.vertices, faces=surface.faces,
                                    bone_indices=surface.bone_indices, bone_weights=surface.bone_weights)
                else:
                    donor = _template_skin_surface(target, donor)
                details = []
                weighted = part
                if transfer_transform is not None:
                    from cdmw.modding.scene_geometry_utils import _copy_submesh_with_transform
                    weighted = _copy_submesh_with_transform(part, transfer_transform)
                ensure_final_target_skin_weights(weighted, donor, target_index=index, summary=details)
                part.bone_indices, part.bone_weights = weighted.bone_indices, weighted.bone_weights
                if shown is not None:
                    # The bind shape depends on the weights: find the one that shows the
                    # model as it was authored with the weights it now has.
                    shown.bone_indices, shown.bone_weights = part.bone_indices, part.bone_weights
                    bind = poses.convert(shown, displayed=False, palette=palette)
                    part.vertices, part.normals = bind.vertices, bind.normals
                report = replace(report, transfer_details=report.transfer_details + tuple(details))
        source.submeshes[index] = part
        reports.append(report)
    if missing_parts:
        names = sorted({name for missing in missing_parts.values() for name in missing})
        if "neutral_bone" in names:
            error = ValueError(
                f"Missing equipment palette bones: {', '.join(names)}. "
                "Blender created neutral_bone because some vertices have zero bone weight; weight every vertex to game bones in Blender "
                "(Edit Mode > Select > Select All by Trait > Ungrouped Vertices) and export again. "
                + "; ".join(f"{part}: {', '.join(missing)}" for part, missing in missing_parts.items())
            )
        else:
            error = ValueError(f"Missing equipment palette bones: {', '.join(names)}. "
                               "Keep imported weights cannot substitute bones. Palette extension requires separate validation. "
                               + "; ".join(f"{part}: {', '.join(missing)}" for part, missing in missing_parts.items()))
        # New Item adds what the user can do about bones the skeleton lacks.
        error.missing_bones = tuple(names)
        raise error
    refresh_mesh_totals(source)
    source.has_bones = any(part.bone_weights for part in source.submeshes)
    return source, tuple(reports)


def edited_rig(skeleton_data, skeleton_path, skeleton_edit):
    """The template's rig with a skeleton edit's bones appended, and its bytes."""
    from cdmw.modding.skeleton_parser import parse_pab
    from cdmw.modding.skeleton_writer import PabEditRefused

    resolved = str(skeleton_path).replace("\\", "/").lower()
    if skeleton_edit.path and skeleton_edit.path != resolved:
        raise ValueError(f"The skeleton edit is for {skeleton_edit.path}, but this template binds to {resolved}.")
    try:
        data = skeleton_edit.apply(skeleton_data).data
    except PabEditRefused as exc:
        raise ValueError(f"The skeleton edit cannot be applied to {resolved}: {exc}") from exc
    return parse_pab(data, skeleton_path), data


def used_added_bones(mesh, skeleton_edit, choices=()):
    """Added bones the kept imported weights use, in the edit's order.

    A zero weight, or a part whose weights are replaced by a transfer, does not
    put a bone into the palette. When no added bone is used the model binds to
    the shipped rig and the edit is not shipped; otherwise the item ships every
    bone of the edit, used or not.
    """
    transferred = {choice.part_index for choice in choices if choice.policy in {"transfer", "body_transfer"}}
    used = set()
    for index, part in enumerate(mesh.submeshes):
        skin = part.interchange_skin
        if index in transferred or not skin or not part.bone_indices:
            continue
        names = [str(skin["nodes"][joint].get("name", "")) for joint in skin["joints"]]
        used.update(names[joint] for row, weights in zip(part.bone_indices, part.bone_weights)
                    for joint, weight in zip(row, weights) if weight > 0 and 0 <= joint < len(names))
    return tuple(name for name in skeleton_edit.bone_names if name in used)


def rig_path(path):
    return str(path).replace("\\", "/").lower()


NO_TEMPLATE_SKELETON = "This template has no skeleton. Weapons, bags, tools and other rigid items have none."


def template_skeleton(snapshot, target_path, skeleton_edit=None, *, skeleton_edits=()):
    """The template's own PAB through snapshot provenance, with a skeleton edit applied.

    ``skeleton_edit`` must be for this rig. Of ``skeleton_edits`` (one per rig, so
    a male and a female variant can each have theirs) the one for this rig is
    used, if any. Returns the parsed rig, its bytes, the shipped PAB's archive
    path and the edit applied (or None).
    """
    from cdmw.core.skeleton_resolver import resolve_skeleton_for_model
    from cdmw.modding.skeleton_parser import parse_pab

    by_path, by_basename = snapshot.archive_index_maps()
    target_data = snapshot.payload(target_path)
    entry, _report = resolve_skeleton_for_model(
        snapshot.entry(target_path), archive_entries_by_normalized_path=by_path,
        archive_entries_by_basename=by_basename, pac_data=target_data,
        read_entry_data=lambda item: snapshot.payload(item.path),
    )
    if entry is None:
        raise ValueError(NO_TEMPLATE_SKELETON)
    skeleton_data = snapshot.payload(entry.path)
    skeleton = parse_pab(skeleton_data, entry.path)
    if skeleton.parser_mode != "fixed" or skeleton.parse_warning:
        raise ValueError("The selected template's skeleton is not a complete fixed-layout PAB.")
    if not resolve_pac_bone_palette(target_data, skeleton):
        raise ValueError(NO_TEMPLATE_SKELETON)
    if skeleton_edit is None:
        skeleton_edit = next((edit for edit in skeleton_edits if edit.path == rig_path(entry.path)), None)
    if skeleton_edit is not None:
        skeleton, skeleton_data = edited_rig(skeleton_data, entry.path, skeleton_edit)
    return skeleton, skeleton_data, entry.path, skeleton_edit


def export_template_rig_glb(snapshot, target_path, output_dir, *, skeleton_edit=None, skeleton_edits=(), stop_event=None,
                            replace=True):
    """Write the template mesh skinned to its rig as GLB, added bones included, for weighting elsewhere.

    The file is ``<stem>_edited_rig.glb`` when a skeleton edit applies to this rig, else ``<stem>_rig.glb``;
    with ``replace`` False an existing file of that name is refused rather than written over.
    """
    from cdmw.domain.cancellation import raise_if_cancelled

    if not replace and skeleton_edit is None and not tuple(skeleton_edits or ()):
        # Without an edit the name is known now: refuse before reading the rig.
        refuse_existing_rig_glb(target_path, output_dir, "_rig")
    raise_if_cancelled(stop_event)
    skeleton, _data, _path, skeleton_edit = template_skeleton(snapshot, target_path, skeleton_edit,
                                                               skeleton_edits=skeleton_edits)
    raise_if_cancelled(stop_event)
    return export_rig_glb(snapshot.payload(target_path), target_path, skeleton, output_dir,
                          suffix="_edited_rig" if skeleton_edit is not None else "_rig", replace=replace)


def rig_glb_name(pac_path, suffix="_rig"):
    """The GLB file name `export_rig_glb` writes for ``pac_path``."""
    from pathlib import PurePosixPath

    return PurePosixPath(str(pac_path).replace("\\", "/")).stem + suffix + ".glb"


def refuse_existing_rig_glb(pac_path, output_dir, suffix="_rig"):
    from pathlib import Path

    target = Path(output_dir) / rig_glb_name(pac_path, suffix)
    if target.exists():
        raise FileExistsError(f"{target} already exists; choose another folder. CDMW does not replace it.")


def export_rig_glb(pac_data, pac_path, skeleton, output_dir, *, suffix="_rig", replace=True):
    """Write a PAC skinned to its PAB as GLB, every bone included, for weighting a new model.

    The file is named after the PAC with ``suffix``. Returns the written paths. With ``replace`` False an
    existing file of that name is refused.
    """
    from pathlib import Path, PurePosixPath
    from cdmw.modding.mesh_glb_interchange import export_glb

    if not replace:
        refuse_existing_rig_glb(pac_path, output_dir, suffix)
    if not tuple(getattr(skeleton, "bones", ()) or ()):
        raise ValueError("No game skeleton is attached to this model, so there is no rig to export.")
    mesh = parse_pac(pac_data, pac_path)
    palette = resolve_pac_bone_palette(pac_data, skeleton)
    if not palette:
        raise ValueError("The attached skeleton does not resolve this model's bone palette, so its rig cannot be exported.")
    mesh.interchange_skeleton = skeleton
    name = PurePosixPath(str(pac_path).replace("\\", "/")).stem + suffix
    paths = export_glb(mesh, output_dir, name, skeleton=skeleton, bone_palette=palette)
    # This is a rig to weight a new model against, not a round-trip package. Its
    # sidecar would make a model saved back over the same name import as one.
    sidecar = Path(paths[0] + ".meta.json")
    sidecar.unlink(missing_ok=True)
    return [path for path in paths if Path(path) != sidecar]


def template_appearance(snapshot, target_path, skeleton, *, stop_event=None):
    """The PABC shape the template is displayed in, on ``skeleton``; None when it has none.

    Browse Archives and the Mesh Editor export a character as it is displayed,
    so this is the other pose an imported rig can rest in.
    """
    from cdmw.core.archive_mesh_appearance import apply_archive_mesh_appearance
    from cdmw.models import RunCancelled

    data = snapshot.payload(target_path)
    by_path, by_basename = snapshot.archive_index_maps()
    try:
        shaped, _notes = apply_archive_mesh_appearance(
            snapshot.entry(target_path), parse_pac(data, target_path), data,
            archive_entries_by_normalized_path=by_path, archive_entries_by_basename=by_basename,
            skeleton=skeleton, bone_palette=resolve_pac_bone_palette(data, skeleton), stop_event=stop_event,
            read_entry_data=lambda entry: snapshot.payload(entry.path))
    except RunCancelled:
        raise
    except Exception:  # noqa: BLE001 - without it only a bind-pose rig is recognised, as the refusal then says
        return None
    return getattr(shaped, "_cdmw_neutral_appearance", None)


def _missing_bone_advice(error, skeleton, pab_path, skeleton_edits):
    """The palette refusal, with what the user can do about bones the skeleton lacks."""
    rig = rig_path(pab_path)
    known = {bone.name for bone in skeleton.bones}
    absent = ", ".join(name for name in getattr(error, "missing_bones", ()) if name not in known)
    if not absent:
        return error
    elsewhere = ", ".join(sorted({edit.path for edit in skeleton_edits if edit.path != rig
                                  and set(absent.split(", ")) & set(edit.bone_names)}))
    if elsewhere:
        advice = ValueError(f"{error} {absent}: added to {elsewhere}, but this model binds to {rig}. "
                            "Add the same bones to this variant's skeleton with Add bones… in the Rig row.")
    else:
        advice = ValueError(f"{error} {absent}: not in {rig}. To weight to new bones, add them with "
                            "Add bones… in the Rig row, then import again.")
    advice.missing_bones = error.missing_bones
    return advice


def prepare_new_item_skin(mesh, snapshot, target_path, *, choices=(), stop_event=None, palette_extension_bones=(),
                          transfer_transform=None, skeleton_edit=None, skeleton_edits=(),
                          attachment_prefab_data: bytes = b""):
    """Resolve the exact captured template/PAB through snapshot provenance.

    With a skeleton edit for the template's rig (``skeleton_edit``, or the
    matching one of ``skeleton_edits``) the binding rig is that PAB with the
    edit's bones appended, and every added bone the imported weights use joins
    the PAC palette. The returned mesh's ``interchange_skeleton_edit`` names the
    edit applied, or None.
    """
    from cdmw.domain.cancellation import raise_if_cancelled

    raise_if_cancelled(stop_event)
    original = snapshot.payload(target_path)
    try:
        skeleton, skeleton_data, pab_path, skeleton_edit = template_skeleton(
            snapshot, target_path, skeleton_edit, skeleton_edits=skeleton_edits)
    except ValueError as exc:
        if "fixed-layout PAB" not in str(exc) and _template_is_static_or_rigid(
            original, target_path, attachment_prefab_data=attachment_prefab_data
        ):
            return _clear_imported_skin_for_static_template(mesh), ()
        raise
    used = used_added_bones(mesh, skeleton_edit, choices) if skeleton_edit is not None else ()
    if skeleton_edit is not None and not used:
        # Nothing ships the edit then (Build plan keeps it only for used bones), so
        # any palette contract must name the shipped rig the plan checks against.
        skeleton, skeleton_data, pab_path, skeleton_edit = template_skeleton(snapshot, target_path)
    palette_extension_bones = tuple(dict.fromkeys((*palette_extension_bones, *used)))
    body = {}
    if any(choice.policy == "body_transfer" for choice in choices):
        from cdmw.services.new_item_skinning import verified_body_surface
        donor_target = original
        if palette_extension_bones:
            from cdmw.modding.pac_palette_extension import extend_pac_palette
            donor_target, _contract = extend_pac_palette(original, skeleton, palette_extension_bones)
        donor, path, report = verified_body_surface(snapshot, skeleton, resolve_pac_bone_palette(donor_target, skeleton))
        body = dict(body_donor=donor, body_path=path, body_report=report)
    appearance = (template_appearance(snapshot, target_path, skeleton, stop_event=stop_event)
                  if any(part.interchange_skin or part.bone_indices for part in mesh.submeshes) else None)
    mesh, dropped, rig_notes = name_companion_rig(mesh, original, skeleton, appearance)
    # Weights that nothing can name are replaced by the template's own.
    choices = tuple(SkinningChoice(choice.part_index, "transfer")
                    if choice.part_index in dropped and choice.policy != "body_transfer" else choice for choice in choices)
    try:
        mapped, reports = preflight_imported_skin(mesh, original, skeleton, target_path, choices=choices, appearance=appearance,
            stop_event=stop_event, palette_extension_bones=palette_extension_bones, transfer_transform=transfer_transform, **body)
    except ValueError as exc:
        if not getattr(exc, "missing_bones", ()):
            raise
        advice = _missing_bone_advice(exc, skeleton, pab_path, skeleton_edits)
        if advice is exc:
            raise
        raise advice from exc
    mapped.interchange_skeleton_edit = skeleton_edit
    reports = tuple(replace(report, transfer_details=(*rig_notes, *report.transfer_details))
                    if report.part_index in dropped else report for report in reports)
    result = mapped, tuple(replace(report, skeleton_sha256=hashlib.sha256(skeleton_data).hexdigest()) for report in reports)
    raise_if_cancelled(stop_event)
    return result
