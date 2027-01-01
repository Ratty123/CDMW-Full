"""Replacement commands and compact UI state for the existing Rust editor."""

from __future__ import annotations

import copy
import hashlib
from dataclasses import replace
from pathlib import Path

from cdmw.domain.mesh.replacement import PART_ID_ATTRIBUTE
from cdmw.services.mesh_replacement_import import (
    initial_replacement_state, prepare_import, compose_import, commit_replacement,
    set_part_inclusion, reset_or_fit_import,
    mesh_with_part_ids,
)
from cdmw.services.mesh_new_parts import with_new_parts
from cdmw.services.mesh_part_joining import combine_parts, join_refusal


def _bridge_import(authoring, pending):
    return getattr(getattr(authoring, "blender_bridge", None), "handoff_token", None) == pending.token


def replacement_cloth_choice(args, *, required):
    """Validate an explicit choice before preparing materials or sending a command."""
    if "preserve_cloth" not in args:
        return None
    choice = args["preserve_cloth"]
    if type(choice) is not bool:
        raise ValueError("Preserve cloth must be enabled or disabled.")
    if required and not choice:
        raise ValueError("Cloth transfer cannot be disabled on a return from Blender.")
    return choice


def replacement_ui_state(authoring):
    session = authoring.shadow_service._session(authoring.shadow_session_id)
    state = session.replacement_state
    experimental = authoring.neutral_appearance is not None or bool(state and state.neutral_appearance is not None)
    reason = ""
    blocked_by = ""
    from cdmw.services.mesh_asset_context import (
        ASSET_ATTRIBUTE, ITEM_SET_REASON, PART_ATTRIBUTE, is_item_set, item_set_bindings)
    editing_set = is_item_set(session.archive_refit_context)
    if editing_set:
        # Import Replacement and the per-part panels that need one file. Material colours,
        # Glow, Include, Cloth amount and Jiggle amount work on a set and do not take this reason.
        reason = ITEM_SET_REASON
        blocked_by = "item_set"
    elif session.archive_refit_context is not None:
        reason = "Finish Morph & Refit, then choose Start next edit pass before changing part inclusion or importing replacements."
        blocked_by = "morph_refit"
    elif getattr(authoring.shadow_service._morph_sessions.get(authoring.shadow_session_id), "profile", None) is not None:
        reason = "Finish Morph & Refit, then choose Start next edit pass before changing part inclusion or importing replacements."
        blocked_by = "morph_refit"
    elif session.output_policy == "free_edit_rebuild":
        reason = (
            "Free Edit exports OBJ geometry without rig weights. "
            "Import Replacement requires an original game mesh with Exact output."
        )
    elif session.mesh_format not in {"pac", "pam", "pamlod"} or not session.original_data or session.lod_index != 0:
        reason = "Replacement requires an eligible original PAC, PAM or PAMLOD at LOD0."
    elif session.output_policy not in {"exact_game_asset", "replacement_game_asset"}:
        reason = "Use an original archive mesh with Exact output before replacing parts."
    digest = state.target_sha256 if state else (session.mesh_asset_source_hash or hashlib.sha256(session.original_data).hexdigest()).lower()
    from cdmw.services.mesh_archive_refit import refit_replacement_garment
    garment = refit_replacement_garment(session.archive_refit_context)
    displayed_state = garment.source.replacement_state if garment is not None else state
    bindings = {part.part_id: part for part in displayed_state.parts} if displayed_state else {}
    garment_indices = set(garment.part_indices) if garment is not None else set()
    parts = []
    mesh = authoring.shadow_service.working_mesh(authoring.shadow_session_id) if editing_set else session.working_mesh
    if editing_set:
        item_set_bindings(mesh, session.archive_refit_context)
    for index, part in enumerate(mesh.submeshes):
        key = (getattr(part, PART_ATTRIBUTE) if editing_set else
               str(getattr(part, PART_ID_ATTRIBUTE, "")) if state or index in garment_indices else f"{digest[:16]}:{index}")
        binding = bindings.get(key)
        parts.append({"index": index, "id": key, "name": part.name or f"Part {index}",
                      "included": key not in session.archive_refit_context.excluded_part_ids if editing_set else binding.included if binding else True,
                      **({"asset_id": getattr(part, ASSET_ATTRIBUTE),
                          "set_material": str(part.name or part.material or "").strip().casefold()}
                         if editing_set else {})})
    pending = authoring.pending_replacement
    payload = {"available": not reason, "reason": reason, "active": state is not None,
               "blocked_by": blocked_by,
               "experimental": experimental,
               "comparison": authoring.replacement_comparison, "parts": parts,
               "weight_notes": list(authoring.replacement_weight_notes),
               "rig_export": rig_export_state(session),
               "has_import": bool(state and any(part.import_positions for part in state.parts)),
               "can_fit": bool(state and any(part.import_positions and not part.kept_vertices for part in state.parts)),
               "join_reason": reason or join_refusal(session.mesh_format, session.hair_state)}
    if editing_set:
        payload["item_set"] = True
        payload["groups"] = [{"id": asset.asset_id, "name": asset.entry.basename}
                             for asset in session.archive_refit_context.assets]
        payload["reference_only"] = [context.selected_entry.basename for context in authoring.item_set_contexts[1:]]
    if pending is not None:
        payload["pending"] = {
            "token": pending.token,
            "mapping_id": pending.mapping_id,
            "source": pending.label,
            "revision": pending.snapshot.mesh_revision,
            "targets": [{**part, "cloth": part["id"] in pending.cloth_target_ids}
                        for part in parts if part["id"] in pending.target_part_ids],
            "cloth_required": _bridge_import(authoring, pending),
            # Hair Tools' own import and a return from Blender always replace their parts.
            "can_add": not payload["join_reason"] and not _bridge_import(authoring, pending)
                       and pending.token != authoring.pending_hair_import_token,
            "new_part_reason": new_part_reason(authoring, pending),
            # ``material`` lets the mapping step apply the same helper rule as Apply.
            "sources": [{"name": part.name or f"Source {index}", "material": str(part.material or part.name),
                         "target": pending.suggested_targets[index],
                         # The moving cloth part this one is an edited copy of: replacing it keeps
                         # the cloth unless the user turns that off.
                         "cloth_target": pending.returned_cloth_ids[index] if pending.returned_cloth_ids else ""}
                        for index, part in enumerate(pending.source.mesh.submeshes)],
            "materials": imported_material_status(pending),
            "weights": pending.skin.payload() if pending.skin is not None else {"rigged": False},
        }
    return payload


def new_part_reason(authoring, pending):
    if _bridge_import(authoring, pending) or pending.token == authoring.pending_hair_import_token:
        return "This import replaces the parts it came from."
    return pending.new_part_reason


def rig_export_state(session):
    """Whether Export Rig GLB can write this model's skeleton, and if not, why."""
    if str(session.mesh_format or "").lower() != "pac" or not session.original_data:
        return {"available": False, "reason": "Export Rig GLB needs a .pac model with a skeleton, opened from Browse Archives."}
    if not tuple(getattr(session.skeleton, "bones", ()) or ()):
        reason = str(getattr(session, "skeleton_resolution_reason", "") or "").strip()
        return {"available": False, "reason": reason or (
            "No skeleton was found for this model. Open it from Browse Archives so CDMW can find its .pab file.")}
    return {"available": True, "reason": ""}


def export_rig(authoring, args):
    """Write the open PAC skinned to its skeleton as GLB, to weight a new model against."""
    from cdmw.services.mesh_skinning_preflight import export_rig_glb

    folder_text = str(args.get("folder", "") or "").strip()
    folder = Path(folder_text).expanduser() if folder_text else None
    if folder is None or not folder.is_dir():
        raise ValueError("Choose an existing folder for the rig GLB.")
    session = authoring.shadow_service._session(authoring.shadow_session_id)
    with session.export_lock:
        state = rig_export_state(session)
        if not state["available"]:
            raise ValueError(state["reason"])
        data, skeleton = bytes(session.original_data), session.skeleton
        path = str(getattr(session.base_mesh, "path", "") or getattr(session.working_mesh, "path", "") or "model.pac")
    paths = export_rig_glb(data, path, skeleton, folder)
    return {"status": "exported", "paths": [str(item) for item in paths], "glb": str(paths[0])}


_IMAGE_SUFFIXES = {".dds", ".png", ".jpg", ".jpeg", ".tga", ".bmp", ".tif", ".tiff", ".webp"}


# The status re-parses the original PAC, so it is kept per pending import and
# mesh revision instead of being rebuilt on every UI refresh.
_MATERIAL_STATUS_CACHE: dict[tuple[str, object], dict] = {}
_MATERIAL_STATUS_CACHE_SIZE = 4


def imported_material_status(pending):
    """What Imported Materials & Textures could use, so the mapping step can
    say when Keep Original Materials will draw the game's textures on the
    imported model's own UVs."""
    key = (pending.token, getattr(pending.snapshot, "mesh_revision", None))
    cached = _MATERIAL_STATUS_CACHE.get(key)
    if cached is None:
        cached = _build_imported_material_status(pending)
        while len(_MATERIAL_STATUS_CACHE) >= _MATERIAL_STATUS_CACHE_SIZE:
            _MATERIAL_STATUS_CACHE.pop(next(iter(_MATERIAL_STATUS_CACHE)))
        _MATERIAL_STATUS_CACHE[key] = cached
    return copy.deepcopy(cached)


def existing_material_status(pending) -> dict[str, object]:
    """Existing Game Materials state and per-part donor bindings for a pending replacement."""

    from cdmw.domain.pac_xml_editor import decode_pac_xml_payload
    from cdmw.services.mesh_existing_materials import assess_existing_ref_dye_status
    from cdmw.services.mesh_replacement_materials import target_sidecar

    detected = getattr(pending, "detected_existing_materials", {}) or {}
    selected = getattr(pending, "selected_existing_materials", {}) or {}
    xml_cache = dict(getattr(pending, "selected_existing_xml", {}) or {})
    sidecar = target_sidecar(pending)
    if detected and sidecar is not None:
        # Check the captured wiring for local donors just as we do for manual picks.
        try:
            xml, _ = decode_pac_xml_payload(sidecar.data)
        except ValueError:
            pass  # An unreadable sidecar is reported on Apply.
        else:
            xml_cache.setdefault(sidecar.path.casefold(), xml)
    material_cache = {}
    has_baked_preview = bool(getattr(pending, "has_baked_preview", False))
    has_provenance = bool(getattr(pending, "has_provenance", False))
    has_foreign_provenance = bool(getattr(pending, "has_foreign_provenance", False))
    default_mode = str(getattr(pending, "default_material_mode", "original") or "original")
    existing_parts = []
    for index, _part in enumerate(getattr(pending.source.mesh, "submeshes", ()) or ()):
        custom_ref = selected.get(index)
        auto_ref = detected.get(index)
        active_ref = custom_ref or auto_ref
        xml_text = ""
        if active_ref is not None:
            xml_text = (
                xml_cache.get(str(active_ref.sidecar_path).casefold())
                or xml_cache.get(str(active_ref.source_mesh_path).casefold())
                or ""
            )
        dye_status, dye_message = assess_existing_ref_dye_status(
            pending.state.target_path, active_ref, xml_text=xml_text, material_cache=material_cache,
        )
        existing_parts.append({
            "source_index": index,
            "label": active_ref.display_label or active_ref.wrapper_name if active_ref is not None else "",
            "wrapper_name": active_ref.wrapper_name if active_ref is not None else "",
            "sidecar_path": active_ref.sidecar_path if active_ref is not None else "",
            "source_mesh_path": active_ref.source_mesh_path if active_ref is not None else "",
            "shader": active_ref.shader if active_ref is not None else "",
            "custom_selected": custom_ref is not None,
            "auto_detected": auto_ref is not None and custom_ref is None,
            "dye_status": dye_status,
            "dye_message": dye_message,
        })
    can_apply_existing = sidecar is not None
    return {
        "default_mode": default_mode,
        "has_existing_provenance": has_provenance or bool(selected),
        "has_foreign_provenance": has_foreign_provenance or bool(selected),
        "has_baked_preview": has_baked_preview,
        "baked_preview_warning": (
            "Baked Blender preview textures cannot reproduce crimson layers or in-game dyeing. Choose Existing Game Materials to keep native shaders and dye masks."
            if has_baked_preview
            else ""
        ),
        "existing_parts": existing_parts,
        "can_apply_existing": can_apply_existing,
    }


def _build_imported_material_status(pending):
    from cdmw.services.mesh_existing_materials import target_material_slots

    files = {str(path).casefold() for path, _digest in pending.material_source_files
             if Path(path).suffix.lower() in _IMAGE_SUFFIXES}
    # Embedded glTF/GLB images have no file of their own; their bindings do.
    files.update(str(texture).casefold()
                 for binding in getattr(pending.source, "material_bindings", ()) or ()
                 for _role, texture in getattr(binding, "texture_slots", ()) or ())
    slots = target_material_slots(pending, pending.target_part_ids)
    status = {"error": pending.material_error, "textures": len(files), "target_slots": slots}
    if not pending.material_error:
        from cdmw.services.mesh_replacement_materials import (
            PLAIN_PBR_SHADERS, helper_material_targets, imported_surface_shared_maps, imported_surface_start,
            plain_pbr_materials, untextured_material_targets)
        shaders = _target_surface_shaders(pending, slots)
        from cdmw.core.pac_xml_surface_layer import SURFACE_SHADERS
        status["surface"] = {**imported_surface_start(pending), "reason": imported_surface_support(pending),
                             # Target parts whose shader keeps its own surface (an eye);
                             # the mapping step names the ones a source is mapped to.
                             "unsupported": sorted(key for key, found in shaders.items() if not found & SURFACE_SHADERS),
                             # Imported materials whose roughness and metallic name one
                             # texture (often a mask from an OBJ export); the step warns.
                             "shared_maps": imported_surface_shared_maps(pending)}
        # The mapping step warns before Apply when a part goes to one of these.
        status["helper_targets"] = sorted(helper_material_targets(pending))
        pbr_targets = sorted(key for key, found in shaders.items()
                             if found & PLAIN_PBR_SHADERS and key not in status["helper_targets"])
        if pbr_targets:
            eligible = plain_pbr_materials(pending)
            status["surface"]["plain_pbr_sources"] = [
                (part.material or part.name or "").strip().casefold() in eligible
                for part in pending.source.mesh.submeshes]
            status["surface"]["plain_pbr_targets"] = pbr_targets
        # Parts whose game material has no texture slot at all (a ghost accessory, a mold).
        try:
            status["untextured_targets"] = sorted(untextured_material_targets(pending))
        except ValueError:
            # An unreadable material file is reported by Apply; the mapping step stays usable.
            status["untextured_targets"] = []

    status.update(existing_material_status(pending))
    return status


def imported_surface_support(pending):
    """Reason the Roughness/Metallic layer cannot apply to the targets, or ""."""
    try:
        check_imported_surface_support(pending)
    except ValueError as exc:
        return str(exc)
    return ""


def _target_surface_shaders(pending, names):
    """{part id: its wrapper shaders} for the given target parts, from the captured .pac_xml.

    A set, because a part can use another shader in each model-property variant.
    """
    from cdmw.core.pac_xml_surface_layer import wrapper_shader_sets
    from cdmw.services.mesh_replacement_materials import _sidecar_text, target_sidecar

    sidecar = target_sidecar(pending)
    if sidecar is None:
        return {}
    shaders = wrapper_shader_sets(_sidecar_text(sidecar.data), set(names.values()))
    return {part_id: shaders[name] for part_id, name in names.items() if name in shaders}


def check_imported_surface_support(pending, targets=None):
    """Raise when none of the target materials can take Roughness/Metallic.

    ``targets`` are the parts Apply maps the import onto (default: every part
    in the import's scope). Parts whose shader keeps its own surface, such as a
    creature's eye, are left as they are; they do not refuse the others.
    """
    from cdmw.core.pac_xml_surface_layer import SURFACE_SHADERS
    from cdmw.services.mesh_existing_materials import target_material_slots
    slots = target_material_slots(pending, pending.target_part_ids if targets is None else targets)
    shaders = _target_surface_shaders(pending, slots)
    if not shaders:
        raise ValueError("Roughness and Metallic need the item's equipment material file.")
    if not any(found & SURFACE_SHADERS for found in shaders.values()):
        raise ValueError("Roughness and Metallic are not available for this item's material shader.")


def _surface_argument(args):
    """Optional (roughness, metallic) for Imported Materials & Textures, each 0..1.

    Absent, Apply writes the default surface (the imported maps or values, else
    the game part's own); present, both are one uniform surface, 0 included.
    """
    if "roughness" not in args and "metallic" not in args:
        return None
    values = []
    for key in ("roughness", "metallic"):
        value = float(args.get(key, 0.0) or 0.0)
        if not 0.0 <= value <= 1.0:
            raise ValueError("Roughness and Metallic must be between 0% and 100%.")
        values.append(value)
    return tuple(values)


def fbx_work_dir(session_root) -> Path:
    """Where an FBX is converted for Import Replacement: beside the session folder, not in
    it. The session folder holds only what CDMW and the editor check; an ``fbx-import``
    folder in it failed CDMW's next state write and closed the editor (2026-11-24). The
    stale-session sweep removes it with the session (its name starts ``session-``)."""

    root = Path(session_root)
    return root.parent / f"{root.name}-fbx-import"


def _set_material_picks(authoring, pending, selected, xml_cache):
    # Reset must also release unused donor XML so it cannot override a
    # freshly captured automatic match when the same model is reimported.
    paths = {path.casefold() for ref in selected.values()
             for path in (ref.sidecar_path, ref.source_mesh_path) if path}
    updated = replace(pending, selected_existing_materials=selected,
                      selected_existing_xml={key: xml for key, xml in xml_cache.items() if key in paths})
    key = (pending.token, pending.snapshot.mesh_revision)
    cached = _MATERIAL_STATUS_CACHE.get(key)
    if cached is not None:
        # A picker changes only the donor rows. Reuse the prepared PAC and texture status.
        _MATERIAL_STATUS_CACHE[key] = {**cached, **existing_material_status(updated)}
    authoring.pending_replacement = updated


def _retain_mapping(previous, pending):
    """Keep row settings on a retry, never the old snapshot or command token."""
    if (previous is None or previous.source_files != pending.source_files
            or previous.state.target_sha256 != pending.state.target_sha256
            or previous.state.target_path != pending.state.target_path
            or set(previous.target_part_ids) != set(pending.target_part_ids)):
        return pending
    # Source indices own the picks. Importer options or companion files can
    # change the part layout even when the geometry files are identical.
    def rows(item):
        return [(part.name, part.material) for part in item.source.mesh.submeshes]

    if rows(previous) != rows(pending):
        return pending
    return replace(pending, mapping_id=previous.mapping_id,
                   selected_existing_materials=dict(previous.selected_existing_materials),
                   selected_existing_xml=dict(previous.selected_existing_xml))


def run_replacement_command(authoring, command, args, stop_event):
    service, session_id = authoring.shadow_service, authoring.shadow_session_id
    from cdmw.services.mesh_asset_context import is_item_set
    if command == "replacement_include" and is_item_set(service._session(session_id).archive_refit_context):
        from cdmw.services.mesh_item_set_editing import set_item_set_inclusion
        set_item_set_inclusion(service, session_id, args.get("part_ids", ()), args.get("included"))
        return {"status": "included"}
    if command in {"replacement_material_colours", "replacement_emission"} and is_item_set(
            service._session(session_id).archive_refit_context):
        # A set's pieces keep their own files: these edits do not need Import Replacement.
        from cdmw.services.mesh_material_colours import set_item_set_emission, set_item_set_material_colours
        handler = set_item_set_material_colours if command == "replacement_material_colours" else set_item_set_emission
        result = handler(authoring, args)
        authoring.replacement_comparison = "edit"
        return result
    if command in {"replacement_cloth", "replacement_jiggle"} and is_item_set(
            service._session(session_id).archive_refit_context):
        from cdmw.services.mesh_item_set_physics import set_item_set_physics
        result = set_item_set_physics(authoring, command, args)
        authoring.replacement_comparison = "edit"
        return result
    if command == "replacement_cancel":
        authoring.pending_replacement = None
        authoring.pending_hair_import_token = ""
        authoring.replacement_weight_notes = ()
        return {"status": "cancelled"}
    if command == "replacement_compare":
        mode = str(args.get("mode", "edit"))
        if mode not in {"edit", "original", "output"}:
            raise ValueError("Unknown replacement comparison mode.")
        if mode == "output":
            snapshot = service.capture_export_snapshot(session_id)
            if snapshot.replacement_state is None:
                raise ValueError("Import a replacement or change output inclusion before previewing output.")
            service._replacement_output_for_snapshot(snapshot)
        authoring.replacement_comparison = mode
        return {"comparison": mode}
    if command == "replacement_export_rig":
        # Reads the original PAC and its skeleton only; works whatever the output mode.
        return export_rig(authoring, args)
    ui = replacement_ui_state(authoring)
    if not ui["available"]:
        raise ValueError(ui["reason"])
    if command == "replacement_choose" and args.get("cancelled"):
        return {"status": "cancelled"}
    # Editing the pending choices does not require another full mesh snapshot.
    if command == "replacement_pick_existing_material":
        pending = authoring.pending_replacement
        if pending is None:
            raise ValueError("Choose a replacement model first.")
        if str(args.get("token", "")) != pending.token:
            raise ValueError("This replacement mapping belongs to an older import. Review the current import before selecting a material.")
        if args.get("cancelled"):
            return {"status": "cancelled"}
        from cdmw.domain.mesh.replacement import ExistingGameMaterialRef
        raw_ref = args.get("_existing_material") or args.get("existing_material")
        ref = raw_ref if isinstance(raw_ref, ExistingGameMaterialRef) else ExistingGameMaterialRef.from_dict(raw_ref)
        xml_text = str(args.get("_existing_xml_text") or "")
        source_indices = args.get("source_indices")
        if source_indices is None and "source_index" in args and args.get("source_index") is not None:
            source_indices = [int(args["source_index"])]
        elif source_indices is None:
            source_indices = list(range(len(getattr(pending.source.mesh, "submeshes", ()) or ())))
        selected = dict(pending.selected_existing_materials)
        xml_cache = dict(pending.selected_existing_xml)
        for idx in source_indices:
            idx_int = int(idx)
            if 0 <= idx_int < len(pending.source.mesh.submeshes):
                selected[idx_int] = ref
        if xml_text:
            xml_cache[str(ref.sidecar_path).casefold()] = xml_text
            if ref.source_mesh_path:
                xml_cache[str(ref.source_mesh_path).casefold()] = xml_text
        _set_material_picks(authoring, pending, selected, xml_cache)
        return {"status": "selected_existing_material"}
    if command == "replacement_clear_existing_material":
        pending = authoring.pending_replacement
        if pending is None:
            raise ValueError("Choose a replacement model first.")
        if str(args.get("token", "")) != pending.token:
            raise ValueError("This replacement mapping belongs to an older import. Review the current import before resetting a material.")
        selected = dict(pending.selected_existing_materials)
        if "source_index" in args and args.get("source_index") is not None:
            selected.pop(int(args["source_index"]), None)
        else:
            selected.clear()
        _set_material_picks(authoring, pending, selected, pending.selected_existing_xml)
        return {"status": "cleared_existing_material"}
    snapshot = service.capture_export_snapshot(session_id, stop_event=stop_event)
    if snapshot.replacement_state is None:
        from cdmw.services.mesh_replacement_added_parts import join_added_parts
        chosen = args.get("part_ids") if isinstance(args.get("part_ids"), (list, tuple)) else ()
        snapshot = join_added_parts(snapshot, service._session(session_id).base_mesh, [
            part["index"] for part in replacement_ui_state(authoring)["parts"] if part["id"] in chosen])
    entry = args.get("_archive_entry")
    dependencies = ()
    if snapshot.replacement_state is None and command in {"replacement_choose", "replacement_include", "replacement_combine", "replacement_islands", "replacement_cloth", "replacement_guides", "replacement_weapon_collisions", "replacement_collision_volumes", "replacement_jiggle", "replacement_physics_profile", "replacement_translucency", "replacement_emission", "replacement_shader_controls", "replacement_material_colours"}:
        from cdmw.services.mesh_replacement_materials import capture_replacement_dependencies
        dependencies = capture_replacement_dependencies(entry, args.get("_archive_dependencies"), stop_event)
        if authoring.neutral_appearance is not None:
            state = replace(initial_replacement_state(snapshot, entry, dependencies),
                            neutral_appearance=authoring.neutral_appearance, neutral_coordinates=True)
            snapshot = replace(snapshot, mesh=mesh_with_part_ids(snapshot, state), replacement_state=state)
    if command == "replacement_choose":
        selected = tuple(str(value) for value in args.get("part_ids", ()))
        if args.get("scope") == "selected" and not selected:
            raise ValueError("Select at least one target part before importing a replacement.")
        pending = prepare_import(snapshot, args.get("source_path", ""), target_part_ids=selected,
                                 entry=entry, dependencies=dependencies, stop_event=stop_event,
                                 blender=args.get("_blender"), work_dir=fbx_work_dir(authoring.root))
        pending = _retain_mapping(authoring.pending_replacement, pending)
        authoring._raise_if_cancelled(stop_event)
        bridge = getattr(authoring, "blender_bridge", None)
        if getattr(bridge, "handoff_seq", None) is not None:
            bridge.bind_replacement(args.get("source_path"), pending.token)
        authoring.pending_replacement = pending
        authoring.replacement_weight_notes = ()
        return {"status": "choose_mapping"}
    if command == "replacement_apply":
        pending = authoring.pending_replacement
        if pending is None:
            raise ValueError("Choose a replacement model first.")
        if str(args.get("token", "")) != pending.token:
            raise ValueError("This replacement mapping belongs to an older import. Review the current import before applying.")
        if pending.apply_revision != snapshot.mesh_revision:
            raise ValueError("The mesh changed after import preparation. Import again before applying.")
        choice = str(args.get("materials", "original") or "original")
        if choice not in {"original", "imported", "existing"}:
            raise ValueError("Choose original, existing, or imported materials.")
        add_to_part = args.get("add_to_part", False)
        if type(add_to_part) is not bool:
            raise ValueError("Add to this part must be enabled or disabled.")
        if add_to_part and (choice != "original" or args.get("part_materials")):
            raise ValueError("What you add to a part uses that part's material. Replace a part to choose another.")
        new_parts = args.get("new_parts", False)
        if type(new_parts) is not bool or (new_parts and (add_to_part or _bridge_import(authoring, pending)
                                                          or pending.token == authoring.pending_hair_import_token)):
            raise ValueError("New parts must be enabled or disabled, and cannot be used with Add to this part.")
        targets = tuple(args.get("targets", ()))
        from_bridge = _bridge_import(authoring, pending)
        preserve_cloth = replacement_cloth_choice(args, required=from_bridge)
        raw_part_materials = args.get("part_materials")
        if new_parts:
            # Everything below replaces the copies these parts start as.
            started_from = targets
            pending, targets = with_new_parts(pending, started_from)
            snapshot = replace(snapshot, original_data=pending.snapshot.original_data)
            if isinstance(raw_part_materials, dict):
                raw_part_materials = [raw_part_materials.get(str(index), raw_part_materials.get(key))
                                      for index, key in enumerate(started_from)]
        part_choices_by_target: dict[str, str] = {}
        existing_by_target: dict[str, object] = {}
        if isinstance(raw_part_materials, list):
            for idx, item_choice in enumerate(raw_part_materials):
                if idx < len(targets) and str(item_choice or "") in {"original", "imported", "existing"}:
                    part_choices_by_target[str(targets[idx])] = str(item_choice)
        elif isinstance(raw_part_materials, dict):
            for k, item_choice in raw_part_materials.items():
                if str(k).isdigit():
                    idx = int(k)
                    if idx < len(targets) and str(item_choice or "") in {"original", "imported", "existing"}:
                        part_choices_by_target[str(targets[idx])] = str(item_choice)
                elif str(item_choice or "") in {"original", "imported", "existing"}:
                    part_choices_by_target[str(k)] = str(item_choice)
        for target_id in targets:
            part_choices_by_target.setdefault(str(target_id), choice)
        for idx, target_id in enumerate(targets):
            if part_choices_by_target.get(str(target_id)) == "existing":
                ref = (
                    pending.selected_existing_materials.get(idx)
                    or pending.detected_existing_materials.get(idx)
                )
                if ref is not None:
                    existing_by_target[str(target_id)] = ref

        files = None
        weights = str(args.get("weights", "") or "") or None
        plain_pbr = args.get("plain_pbr", True) is True
        uses_existing = choice == "existing" or "existing" in part_choices_by_target.values()
        uses_imported = choice == "imported" or "imported" in part_choices_by_target.values()
        if uses_existing:
            from cdmw.services.mesh_existing_materials import (
                find_existing_material_slot_conflicts,
                prepare_existing_and_mixed_materials,
            )

            conflicts = find_existing_material_slot_conflicts(
                pending,
                targets,
                part_choices=part_choices_by_target,
            )
            if conflicts:
                first = conflicts[0]
                raise ValueError(
                    f"{first['target_name']} has multiple imported parts with different Existing Game Materials ({', '.join(first['donors'])}). Map each donor material to a separate game part (each .pac part holds one shader), or select one shared material for both."
                )

            surface = None
            if uses_imported:
                surface = _surface_argument(args)
                if surface is not None:
                    imported_only = tuple(
                        str(t) for t in targets if part_choices_by_target.get(str(t)) == "imported"
                    )
                    check_imported_surface_support(pending, imported_only)
            files = prepare_existing_and_mixed_materials(
                pending,
                targets,
                authoring.root,
                stop_event,
                part_choices=part_choices_by_target,
                existing_materials=existing_by_target,
                xml_cache=pending.selected_existing_xml,
                archive_source=args.get("_archive_source"),
                surface=surface,
                skin_policy=weights,
                plain_pbr=plain_pbr,
            )
        elif uses_imported:
            from cdmw.services.mesh_replacement_materials import prepare_imported_materials
            surface = _surface_argument(args)
            if surface is not None:
                check_imported_surface_support(pending, targets)
            files = prepare_imported_materials(pending, targets, authoring.root, stop_event, surface=surface,
                                               skin_policy=weights, plain_pbr=plain_pbr)
        skin_notes = []
        mesh, state = compose_import(
            pending,
            targets,
            material_choice=choice,
            companion_files=files,
            skin_policy=weights,
            skin_notes=skin_notes,
            part_material_choices=part_choices_by_target if part_choices_by_target else None,
            existing_materials=existing_by_target if existing_by_target else None,
            preserve_cloth=from_bridge if preserve_cloth is None else preserve_cloth,
            add_to_part=add_to_part,
        )
        authoring._preflight_mesh_document_capacity(mesh)
        from cdmw.services.mesh_rust_replacement_materials import stage_replacement_materials
        from cdmw.services.mesh_existing_materials import capture_existing_material_textures
        state = capture_existing_material_textures(mesh, state, args.get("_archive_source"), stop_event)
        stage_replacement_materials(authoring, mesh, state, stop_event)
        hair_state = None
        label = "Add new parts" if new_parts else "Add to part" if add_to_part else "Import replacement"
        if (authoring.pending_hair_import_token == pending.token and snapshot.hair_state is not None
                and not snapshot.hair_state.payload.get("converted")):
            # Import custom hair mesh converts only once the mapping is applied.
            from cdmw.services.mesh_rust_hair import converted_hair_state
            hair_state, label = converted_hair_state(snapshot.hair_state.payload), "Import custom hair mesh"
        from cdmw.services.mesh_replacement_output import ClothTransferError
        try:
            result = commit_replacement(service, snapshot, mesh, state, label=label, stop_event=stop_event,
                                        hair_state=hair_state, texture_batch=args.get("_bridge_texture_batch", ()))
        except ClothTransferError as exc:
            if from_bridge:  # its cloth transfer cannot be turned off
                raise
            raise ValueError(f"{exc} To import it without the original cloth physics, turn off "
                             "Transfer original cloth bindings.") from exc
        authoring.pending_replacement = None
        authoring.pending_hair_import_token = ""
        authoring.replacement_weight_notes = tuple(dict.fromkeys(skin_notes))
    elif command == "replacement_include":
        result = set_part_inclusion(service, snapshot, args.get("part_ids", ()), bool(args.get("included", True)),
                                    entry=entry, dependencies=dependencies, stop_event=stop_event)
    elif command == "replacement_combine":
        result = combine_parts(service, snapshot, args.get("keep"), args.get("part_ids", ()),
                               entry=entry, dependencies=dependencies, stop_event=stop_event)
    elif command == "replacement_islands":
        from cdmw.services.mesh_island_authoring import set_island_inclusion
        result = set_island_inclusion(authoring, snapshot, args, entry=entry,
                                     dependencies=dependencies, stop_event=stop_event)
    elif command == "replacement_cloth":
        from cdmw.services.mesh_rust_cloth import set_cloth_rule
        result = set_cloth_rule(authoring, snapshot, args, entry=entry,
                               dependencies=dependencies, stop_event=stop_event)
    elif command == "replacement_guides":
        from cdmw.services.mesh_rust_cloth_guides import set_guide_rule
        result = set_guide_rule(authoring, snapshot, args, entry=entry,
                               dependencies=dependencies, stop_event=stop_event)
    elif command == "replacement_weapon_collisions":
        from cdmw.services.mesh_rust_weapon_collisions import set_weapon_collisions
        result = set_weapon_collisions(authoring, snapshot, args, entry=entry,
                                      dependencies=dependencies, stop_event=stop_event)
    elif command == "replacement_collision_volumes":
        from cdmw.services.mesh_collision_volumes import set_collision_volume_edit
        result = set_collision_volume_edit(authoring, snapshot, args, entry=entry,
                                           dependencies=dependencies, stop_event=stop_event)
    elif command == "replacement_shader_controls":
        from cdmw.services.mesh_shader_controls import set_shader_controls
        result = set_shader_controls(authoring, snapshot, args, entry=entry, dependencies=dependencies, stop_event=stop_event)
    elif command == "replacement_material_colours":
        from cdmw.services.mesh_material_colours import set_material_colours
        result = set_material_colours(authoring, snapshot, args, entry=entry, dependencies=dependencies, stop_event=stop_event)
    elif command == "replacement_emission":
        from cdmw.services.mesh_emission import set_emission
        result = set_emission(authoring, snapshot, args, entry=entry, dependencies=dependencies, stop_event=stop_event)
    elif command == "replacement_translucency":
        from cdmw.services.mesh_translucency import set_translucency
        result = set_translucency(authoring, snapshot, args, entry=entry,
                                  dependencies=dependencies, stop_event=stop_event)
    elif command == "replacement_jiggle":
        from cdmw.services.mesh_rust_jiggle import set_jiggle_rule
        result = set_jiggle_rule(authoring, snapshot, args, entry=entry,
                                dependencies=dependencies, stop_event=stop_event)
    elif command == "replacement_physics_profile":
        from cdmw.services.mesh_rust_physics_profiles import set_physics_profile_rule
        result = set_physics_profile_rule(authoring, snapshot, args, entry=entry,
                                        dependencies=dependencies, stop_event=stop_event)
    elif command in {"replacement_fit", "replacement_reset"}:
        result = reset_or_fit_import(service, snapshot, fit=command == "replacement_fit", stop_event=stop_event)
    else:
        raise ValueError(f"Unsupported replacement command: {command}")
    authoring.replacement_comparison = "edit"
    return result
