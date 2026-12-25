"""Physics of the files in an open item set: what each part has, and how much of it to keep.

Each file of a set keeps its own guide mesh, displayed shape and physics profiles, so
every part is read from the file it came from. Cloth amount and Jiggle amount are kept in
the set context by source part, and Build Mod patches them into that part's own file with
the writers a single file uses. The tools that build or play a simulation need one rig and
one guide mesh; they stay with a file opened on its own and say so.
"""
from __future__ import annotations

from dataclasses import replace
import hashlib

from cdmw.domain.mesh.cloth import PacClothRule
from cdmw.domain.mesh.jiggle import PacJiggleRule
from cdmw.modding.pac_cloth import apply_pac_cloth_rules, pac_cloth_lods
from cdmw.modding.pac_jiggle import PAC_JIGGLE_OFFSET, apply_pac_jiggle_rules, reduce_pac_jiggle_byte
from cdmw.services.mesh_asset_context import ORIGIN_ATTRIBUTE, is_item_set


def _files(authoring, context):
    """{asset id: its cloth, jiggle and profile facts}, read once per file and session."""
    cache = authoring.item_set_physics_cache
    live = {asset.asset_id for asset in context.assets}
    for stale in set(cache) - live:
        del cache[stale]
    for index, asset in enumerate(context.assets):
        if asset.asset_id not in cache:
            cache[asset.asset_id] = _inspect(asset, authoring.physics_profile_context if index == 0 else None)
    return cache


def _inspect(asset, profile_context):
    from cdmw.services.mesh_rust_cloth import cloth_source_metadata
    from cdmw.services.mesh_rust_jiggle import jiggle_source_metadata

    data = asset.source.original_data
    try:
        levels = pac_cloth_lods(data)
    except ValueError:
        levels = None  # Each reader states the reason itself.
    cloth = cloth_source_metadata(data, asset.neutral_appearance, levels)
    jiggle = jiggle_source_metadata(data, asset.neutral_appearance, levels)
    # The parsed parts are only needed to find each vertex's jiggle value.
    source_parts = jiggle.pop("source_parts", ())
    jiggle.pop("source_heights", None)
    cloth.pop("source_parts", None)
    jiggle["bytes"] = [[data[offset + PAC_JIGGLE_OFFSET] for offset in part.source_vertex_offsets]
                       for part in source_parts]
    return {"cloth": cloth, "jiggle": jiggle, "profiles": _profiles(asset, profile_context)}


def _profiles(asset, context):
    from cdmw.services.mesh_physics_profiles import resolve_mesh_physics_profiles
    from cdmw.services.mesh_rust_physics_profiles import _profile_preview

    entries = getattr(asset.dependency_context, "entries_by_basename", None)
    if (context is None or context.source_identity != asset.entry.identity) and entries:
        context = resolve_mesh_physics_profiles(asset.entry, entries)
    if context is None or context.source_identity != asset.entry.identity:
        # A reopened draft has no archive to read the profiles from.
        return {"reason": "", "bindings": (), "documents": []}
    symbols = {binding.profile_path: binding.profile_name for binding in context.bindings if binding.profile_path}
    return {"reason": context.problem, "bindings": context.bindings,
            "documents": [{**_profile_preview(document), "name": symbols.get(document.path, "")}
                          for document in context.profiles]}


def _source_rows(authoring, replacement):
    """(part row, asset, its facts, index in its file, live part) for every part of the set."""
    session = authoring.shadow_service._session(authoring.shadow_session_id)
    context = session.archive_refit_context
    files = _files(authoring, context)
    owners = {asset.source_part_id(index): (asset, index)
              for asset in context.assets for index in range(len(asset.source.mesh.submeshes))}
    submeshes = authoring.shadow_service.working_mesh(authoring.shadow_session_id).submeshes
    for part in replacement["parts"]:
        live = submeshes[part["index"]]
        asset, index = owners[getattr(live, ORIGIN_ATTRIBUTE)]
        yield part, asset, files[asset.asset_id], index, live


def _rules(context):
    return {origin: (cloth, jiggle) for origin, cloth, jiggle in context.physics_rules}


def _context(authoring):
    return authoring.shadow_service._session(authoring.shadow_session_id).archive_refit_context


def item_set_cloth_ui_state(authoring, replacement):
    rules = _rules(_context(authoring))
    parts, inspected, reasons = [], [], {}
    for part, asset, facts, index, _live in _source_rows(authoring, replacement):
        cloth = facts["cloth"]
        if index >= len(cloth["parts"]):
            reasons.setdefault(asset.asset_id, f"{asset.entry.basename}: {cloth['reason']}")
            continue
        rule = rules.get(asset.source_part_id(index), (None, None))[0]
        row = {**part, **cloth["parts"][index], "guides": cloth["guides"], "rule": rule.to_dict() if rule else None}
        inspected.append(row)
        # A body loaded for fitting is never written, so its cloth cannot be edited.
        if any(row["lod_counts"]) and asset.role != "body":
            parts.append(row)
    inspection = "\n".join(reasons.values())
    reason = "" if parts else inspection or "The files of this set have no cloth bindings."
    return {"available": not reason, "reason": reason, "parts": parts, "source_only": False,
            "lod_count": max((len(row["lod_counts"]) for row in parts), default=0),
            "inspected_parts": inspected, "inspection_reason": inspection, "guides": {},
            "one_piece_reason": replacement["reason"]}


def _jiggle_blocked(context):
    from cdmw.domain.mesh.jiggle_transfer import JIGGLE_TRANSFER_KEY

    if context.refit_extension(JIGGLE_TRANSFER_KEY) is not None:
        return "Morph & Refit transfers the body's jiggle to this set. Restore the original jiggle there to edit it here."
    return ""


def item_set_jiggle_ui_state(authoring, replacement):
    context = _context(authoring)
    rules = _rules(context)
    parts, overlay, reasons = [], [], {}
    for part, asset, facts, index, live in _source_rows(authoring, replacement):
        jiggle = facts["jiggle"]
        if index >= len(jiggle["parts"]):
            reasons.setdefault(asset.asset_id, f"{asset.entry.basename}: {jiggle['reason']}")
            continue
        source, values = jiggle["parts"][index], jiggle["bytes"][index]
        rule = rules.get(asset.source_part_id(index), (None, None))[1]
        original = asset.source.mesh.submeshes[index]
        preview = {"available": False}
        if (live.topology_provenance is None and len(live.vertices) == len(values)
                and list(live.source_vertex_map) == list(range(len(values))) and live.faces == original.faces):
            current = values if rule is None else [
                reduce_pac_jiggle_byte(value, rule.retained)
                if rule.below_y is None or point[1] < rule.below_y else value
                for value, point in zip(values, live.vertices)]
            preview = {"available": True, "vertex_count": len(values), "current_bytes": current}
        overlay.append({"index": part["index"], "preview": preview})
        if any(source["lod_counts"]) and asset.role != "body":
            parts.append({**part, **source, "rule": rule.to_dict() if rule else None})
    reason = _jiggle_blocked(context)
    if not reason and not parts:
        reason = "\n".join(reasons.values()) or "The files of this set have no vertex jiggle contribution."
    return {"available": not reason, "reason": reason, "parts": parts, "overlay_parts": overlay, "bone_regions": [],
            "lod_count": max((len(row["lod_counts"]) for row in parts), default=0),
            "collision_inputs": {}, "weapon_placement": None,
            "decoded": {"available": False, "reason": replacement["reason"],
                        "cloth": {"available": False, "reason": replacement["reason"],
                                  "weapon_collider_reason": replacement["reason"]}},
            "one_piece_reason": replacement["reason"]}


def item_set_profiles_ui_state(authoring, replacement):
    """Each part's own profile assignments. Editing a profile needs the file on its own."""
    parts, documents = [], {}
    for part, asset, facts, index, _live in _source_rows(authoring, replacement):
        name = str(asset.source.mesh.submeshes[index].name or "")
        profiles = facts["profiles"]
        parts.append({**part, "source_name": name, "reason": profiles["reason"], "bindings": [
            {"variant": binding.variant_index, "profile": binding.profile_name, "path": binding.profile_path,
             "material": binding.material_name, "reason": binding.problem}
            for binding in profiles["bindings"] if name and binding.submesh_name.casefold() == name.casefold()]})
        for document in profiles["documents"]:
            documents.setdefault((document["path"].casefold(), document["sha256"]), document)
    return {"available": False, "reason": replacement["reason"], "parts": parts,
            "profiles": list(documents.values()), "sources": [], "groups": [], "variants": []}


def set_item_set_physics(authoring, command, args):
    """``replacement_cloth`` or ``replacement_jiggle`` for parts of a set: one Undo step."""
    from cdmw.services.mesh_rust_replacement import replacement_ui_state

    cloth = command == "replacement_cloth"
    replacement = replacement_ui_state(authoring)
    ui = (item_set_cloth_ui_state if cloth else item_set_jiggle_ui_state)(authoring, replacement)
    if not ui["available"]:
        raise ValueError(ui["reason"])
    reset = args.get("reset", False)
    if type(reset) is not bool:
        raise ValueError("Invalid cloth reset request." if cloth else "Invalid jiggle reset request.")
    keys = args.get("part_ids")
    if (not isinstance(keys, (list, tuple)) or not keys or any(not isinstance(key, str) for key in keys)
            or len(set(keys)) != len(keys)):
        raise ValueError("Choose at least one cloth part." if cloth else "Choose unique jiggle parts.")
    if not set(keys) <= {part["id"] for part in ui["parts"] if part["included"]}:
        raise ValueError("Choose parts that move as cloth and are included in the mod." if cloth
                         else "Choose included parts with editable jiggle data.")
    if args.get("bone_slots") is not None:
        raise ValueError(replacement["reason"])
    rule = None if reset else (PacClothRule if cloth else PacJiggleRule).from_dict(args.get("rule"))
    if not cloth and rule is not None and rule.bone_retained:
        raise ValueError("Choose a named bone region before setting regional jiggle.")
    service, session_id = authoring.shadow_service, authoring.shadow_session_id
    session = service._session(session_id)
    selected = {part["index"] for part in ui["parts"] if part["id"] in keys}
    with session.export_lock:
        context = session.archive_refit_context
        rules = _rules(context)
        # The rule belongs to the part in the file, so pieces split from it share it.
        for origin in {getattr(part, ORIGIN_ATTRIBUTE) for index, part in
                       enumerate(service.working_mesh(session_id).submeshes) if index in selected}:
            old = rules.get(origin, (None, None))
            rules[origin] = (rule, old[1]) if cloth else (old[0], rule)
        updated = _with_rules(context, rules)
        if updated == context:
            return service.session_view(session_id)
        if cloth:
            label = "Restore cloth influence" if reset else "Edit cloth influence"
        else:
            label = "Restore original jiggle" if reset else "Set jiggle contribution"
        service._push_history(session, prefer_native=True, action="item_set_physics_edit", label=label)
        session.undo_stack[-1].restore_archive_refit_context = True
        session.undo_stack[-1].archive_refit_context = context
        session.archive_refit_context = updated
        session.revision += 1
        service._schedule_mesh_layer_autosave(session)
    return service.session_view(session_id)


def _with_rules(context, rules):
    return replace(context, physics_rules=tuple(sorted(
        ((origin, *pair) for origin, pair in rules.items() if any(pair)), key=lambda row: row[0])))


# ----- drafts and output ----------------------------------------------------------------

def save_item_set_physics(context):
    return [{"part": origin, **({"cloth": cloth.to_dict()} if cloth else {}),
             **({"jiggle": jiggle.to_dict()} if jiggle else {})} for origin, cloth, jiggle in context.physics_rules]


def load_item_set_physics(rows, context):
    """The draft's physics edits, checked against the parts of the set's files."""
    if not is_item_set(context) or not isinstance(rows, list) or len(rows) > 4096:
        raise ValueError("Item set draft has invalid physics settings")
    origins = {asset.source_part_id(index) for asset in context.assets if asset.role != "body"
               for index in range(len(asset.source.mesh.submeshes))}
    rules = {}
    for row in rows:
        if (not isinstance(row, dict) or set(row) - {"part", "cloth", "jiggle"}
                or row.get("part") not in origins or row["part"] in rules):
            raise ValueError("Item set draft physics settings name a part that is not in the set")
        rules[row["part"]] = (PacClothRule.from_dict(row["cloth"]) if "cloth" in row else None,
                              PacJiggleRule.from_dict(row["jiggle"]) if "jiggle" in row else None)
    return _with_rules(context, rules).physics_rules


def asset_physics_rules(context, asset, inclusion):
    """((index in the file, cloth rule, jiggle rule), ...) for the parts the build includes."""
    rules = _rules(context)
    if asset.role == "body" or not rules:
        return ()
    return tuple((index, *rules[asset.source_part_id(index)]) for index, included in enumerate(inclusion)
                 if included and asset.source_part_id(index) in rules)


def apply_item_set_physics(rebuilt, snapshot):
    """Patch the kept cloth and jiggle into one file, after its geometry was written."""
    from cdmw.modding.mesh_importer import _diff_byte_ranges

    if not snapshot.asset_physics_rules:
        return rebuilt
    appearance = snapshot.asset_appearance
    data = apply_pac_cloth_rules(rebuilt.data, {index: cloth for index, cloth, _ in snapshot.asset_physics_rules
                                                if cloth is not None}, appearance=appearance)
    data = apply_pac_jiggle_rules(data, {index: jiggle for index, _, jiggle in snapshot.asset_physics_rules
                                         if jiggle is not None}, appearance=appearance)
    if data == rebuilt.data:
        return rebuilt
    # Only vertex records change, never the file's layout.
    report = replace(rebuilt.report, rebuilt_asset_hash=hashlib.sha256(data).hexdigest(), rebuilt_size=len(data),
                     changed_byte_ranges=_diff_byte_ranges(snapshot.original_data, data),
                     byte_identical=data == snapshot.original_data)
    return replace(rebuilt, data=data, report=report)
