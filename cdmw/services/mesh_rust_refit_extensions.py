"""Morph & Refit's port, jiggle-transfer and body-hiding settings for the Rust Mesh Editor.

The Rust Morph & Refit page draws these from ``state["morph_refit_extensions"]``
and sends ``refit_jiggle_transfer``, ``refit_body_hiding`` and
``refit_port_outfit`` commands, which run here on the authoring worker. Each
setting is the same versioned record Build Mod, drafts and the
``mesh.refit_*`` AI tools use (``ArchiveRefitContext.refit_extensions``).

A jiggle transfer is also previewed live: the transfer Build Mod would run is
measured on the garment Parts as the editor shows them (fitted, sculpted) and
the resulting LOD 0 byte-38 values feed the viewport's Show jiggle regions and
Jiggle motion preview (``state["jiggle"]["refit_transfer"]``). The preview is
computed by a command, never inside ``state_payload``, and is marked stale once
the mesh changes. It is editor geometry, not in-game jiggle.

The batch queue is UI-thread state; ``refit_batch`` commands carry the state
the tab prepared (``_refit_batch``) and only echo it.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from cdmw.domain.mesh.body_hiding import (
    BODY_HIDING_KEY,
    CONFLICT_WARNING,
    BodyHidingChoice,
)
from cdmw.domain.mesh.cross_body import CROSS_BODY_KEY
from cdmw.domain.mesh.jiggle_transfer import JIGGLE_TRANSFER_KEY, JiggleTransferSettings

PAC_JIGGLE_OFFSET = 38
PAC_JIGGLE_MASK = 0x0F
#: Parts beyond this many vertices are left Unknown in the preview, so one state line stays small.
PREVIEW_PART_VERTEX_LIMIT = 40_000
#: All previewed Parts together; the rest show Unknown.
PREVIEW_TOTAL_VERTEX_LIMIT = 60_000

COMMANDS = frozenset({"refit_jiggle_transfer", "refit_body_hiding", "refit_port_outfit", "refit_batch"})
JIGGLE_ACTIONS = ("apply", "undo", "redo", "restore", "preview")
BODY_HIDING_ACTIONS = ("load_tags", "set", "clear")
PORT_ACTIONS = ("choose", "clear", "strict")
BATCH_ACTIONS = ("add_outfit", "remove", "clear", "start", "cancel", "show_flagged")


class RefitExtensionError(ValueError):
    pass


def _session(authoring):
    return authoring.shadow_service._session(authoring.shadow_session_id)


def _context(authoring):
    context = getattr(_session(authoring), "archive_refit_context", None)
    if context is None:
        raise RefitExtensionError("Load a body and garments in Morph & Refit first.")
    from cdmw.services.mesh_asset_context import is_item_set

    if is_item_set(context):
        raise RefitExtensionError("A worn set opened together has no single Fit body; load a body in Morph & Refit.")
    return context


def _morph_state(authoring, *, query: bool = True):
    """The morph state the last query remembered; a command may ask the runtime when none is."""
    service, sid = authoring.shadow_service, authoring.shadow_session_id
    try:
        cached = service.cached_morph_state(sid)
        if cached is not None or not query:
            return cached
        return service.cached_morph_state_from_runtime(sid)
    except (KeyError, RuntimeError, TypeError, ValueError):
        return None


def _mesh_revision(authoring) -> int:
    """Advances only when the mesh changes, so a selection keeps the preview current."""
    return int(getattr(authoring, "mesh_change_generation", 0) or 0)


def _bodies_and_garments(context, morph_state):
    from cdmw.services.mesh_archive_refit import archive_refit_body_assets

    bodies = tuple(archive_refit_body_assets(context, morph_state) or ())
    body_ids = {asset.entry.identity for asset in bodies}
    garments = set(getattr(getattr(morph_state, "refit", None), "garment_submesh_indices", ()) or ())
    outfits = tuple(asset for asset in context.assets
                    if asset.entry.identity not in body_ids and garments.intersection(asset.part_indices))
    return bodies, outfits, garments


def _settings_key(settings: JiggleTransferSettings | None) -> str:
    return "" if settings is None else json.dumps(settings.to_dict(), sort_keys=True)


# ----- the live jiggle preview -------------------------------------------------------------------


def _shown_points(mesh, part_index: int, expected: int):
    """The editor's positions for one session Part, when its records are still the PAC's LOD 0."""
    submeshes = tuple(getattr(mesh, "submeshes", ()) or ())
    if not 0 <= part_index < len(submeshes):
        return None
    part = submeshes[part_index]
    vertices = tuple(getattr(part, "vertices", ()) or ())
    if len(vertices) != expected or getattr(part, "topology_provenance", None) is not None:
        return None
    mapping = getattr(part, "source_vertex_map", None)
    if mapping and list(mapping) != list(range(expected)):
        return None
    return vertices


def compute_jiggle_preview(authoring, settings: JiggleTransferSettings, stop_event=None) -> dict[str, Any]:
    """Run the Build Mod transfer on the shown garment and return LOD 0 bytes per session Part."""
    from cdmw.modding.pac_cloth import pac_cloth_lods
    from cdmw.modding.pac_jiggle_transfer import transfer_body_jiggle
    from cdmw.services.mesh_refit_reference_lookup import (
        _dependencies,
        _reader,
        _skeleton,
    )
    from cdmw.services.mesh_service_morph_jiggle import plan_jiggle_transfer

    context = _context(authoring)
    morph_state = _morph_state(authoring)
    session = _session(authoring)
    mesh = session.working_mesh
    bodies, outfits, _garments = _bodies_and_garments(context, morph_state)
    if len(bodies) != 1:
        raise RefitExtensionError("Jiggle transfer needs exactly one loaded body for the Fit to follow.")
    if not outfits:
        raise RefitExtensionError("Bind at least one garment before transferring body jiggle.")
    dependencies = _dependencies(context)
    if dependencies is None:
        raise RefitExtensionError("Jiggle transfer needs the archive files the body was loaded with; reopen the body.")
    read = _reader(None)

    def skeleton_for(asset):
        resolved = _skeleton(asset, dependencies, read)
        if isinstance(resolved, str):
            raise RefitExtensionError(f"Jiggle transfer: {resolved}.")
        return resolved.skeleton

    body = bodies[0]
    body_data = bytes(getattr(body.source, "original_data", b"") or b"")
    body_levels = pac_cloth_lods(body_data) if body_data else None
    body_points = None
    if body_levels is not None:
        shown = [_shown_points(mesh, int(session_index), len(part.vertices))
                 for session_index, part in zip(body.part_indices, body_levels[0].submeshes, strict=False)]
        if len(shown) == len(body_levels[0].submeshes) and all(points is not None for points in shown):
            body_points = shown
    preview_settings = replace(settings, blend_bone_weights=False)  # byte 38 does not depend on the blend
    plan = plan_jiggle_transfer(context, morph_state, mesh, preview_settings, skeleton_for, body_points=body_points)
    rows: list[dict[str, Any]] = []
    notes: list[str] = []
    raised = considered = 0
    budget = PREVIEW_TOTAL_VERTEX_LIMIT
    for asset in outfits:
        planned = plan.garments.get(asset.entry.identity)
        data = bytes(getattr(asset.source, "original_data", b"") or b"")
        if planned is None or not data:
            continue
        rigid_parts, rigid_vertices, names, appearance = planned
        levels = pac_cloth_lods(data)
        overrides, unknown = {}, set()
        for local, (session_index, part) in enumerate(zip(asset.part_indices, levels[0].submeshes, strict=False)):
            points = _shown_points(mesh, int(session_index), len(part.vertices))
            if points is None or len(part.vertices) > PREVIEW_PART_VERTEX_LIMIT or len(part.vertices) > budget:
                unknown.add(local)
                continue
            budget -= len(part.vertices)
            overrides[local] = points
        result, report = transfer_body_jiggle(
            data, plan.surface, names, preview_settings, rigid_parts=rigid_parts, rigid_vertices=rigid_vertices,
            appearance=appearance, stop_event=stop_event, lod0_points=overrides, lod_limit=1)
        for row in report.parts:
            raised += row.raised
            considered += row.vertices
        for local, (session_index, part) in enumerate(zip(asset.part_indices, levels[0].submeshes, strict=False)):
            if local in unknown:
                rows.append({"index": int(session_index), "preview": {"available": False}})
                continue
            original = [data[offset + PAC_JIGGLE_OFFSET] for offset in part.source_vertex_offsets]
            current = [result[offset + PAC_JIGGLE_OFFSET] for offset in part.source_vertex_offsets]
            rows.append({"index": int(session_index), "name": str(part.name), "preview": {
                "available": True, "vertex_count": len(original),
                "original_bytes": original, "current_bytes": current,
                "original_vertices": [i for i, v in enumerate(original) if v & PAC_JIGGLE_MASK != PAC_JIGGLE_MASK],
                "current_vertices": [i for i, v in enumerate(current) if v & PAC_JIGGLE_MASK != PAC_JIGGLE_MASK],
            }})
        if unknown:
            notes.append(f"{len(unknown)} Part(s) of {asset.entry.path} changed topology or are too large to "
                         "preview; Build Mod still transfers them.")
    if body_points is None:
        notes.append("The body was measured as loaded, not as currently shaped.")
    return {"parts": rows, "raised": raised, "vertices": considered, "notes": notes,
            "summary": f"Preview: {raised} of {considered} garment vertices take the body's jiggle (LOD 0)."}


def _store_preview(authoring, settings: JiggleTransferSettings | None, stop_event=None) -> None:
    if settings is None:
        authoring.refit_jiggle_preview = None
        return
    key = (_settings_key(settings), _mesh_revision(authoring))
    try:
        preview = compute_jiggle_preview(authoring, settings, stop_event)
        preview["error"] = ""
    except (RefitExtensionError, ValueError) as exc:
        preview = {"parts": [], "error": str(exc), "summary": "", "notes": []}
    preview["key"] = key
    authoring.refit_jiggle_preview = preview


def jiggle_refit_overlay(authoring) -> dict[str, Any] | None:
    """``state["jiggle"]["refit_transfer"]``: the cached preview, or None without a transfer."""
    try:
        context = _context(authoring)
    except RefitExtensionError:
        return None
    record = context.refit_extension(JIGGLE_TRANSFER_KEY)
    preview = getattr(authoring, "refit_jiggle_preview", None)
    if not record or not preview:
        return None
    settings = JiggleTransferSettings.from_dict(record)
    key = preview.get("key")
    stale = key is None or key[0] != _settings_key(settings) or key[1] != _mesh_revision(authoring)
    if preview.get("error"):
        return {"available": False, "reason": preview["error"], "stale": stale, "overlay_parts": []}
    return {"available": not stale, "stale": stale, "experimental": True,
            "reason": "The outfit changed since this preview; refresh it in Morph & Refit." if stale else "",
            "summary": preview.get("summary", ""), "overlay_parts": [] if stale else preview["parts"]}


# ----- the state payload -------------------------------------------------------------------------


def refit_extensions_ui_state(authoring, morph_state=None) -> dict[str, Any]:
    """Cheap: settings records, history flags and cached text; nothing is computed or queried.

    ``morph_state`` is the one ``state_payload`` already holds: a mapping while an
    opening editor's morph query has not answered (or failed), else the state.
    """
    from cdmw.services.mesh_service_morph_jiggle import JiggleTransferHistory

    try:
        context = _context(authoring)
    except RefitExtensionError as exc:
        return {"available": False, "reason": str(exc)}
    if isinstance(morph_state, Mapping):
        return {"available": False, "preparing": bool(morph_state.get("preparing")),
                "reason": "Morph data is still being prepared." if morph_state.get("preparing")
                else str(morph_state.get("reason", "") or "Morph & Refit is unavailable.")}
    if morph_state is None:
        morph_state = _morph_state(authoring, query=False)
    bodies, outfits, garments = _bodies_and_garments(context, morph_state)
    reason = ""
    if len(bodies) != 1:
        reason = "Load one body for the Fit to follow."
    elif not outfits:
        reason = "Bind garments in Setup first."
    jiggle_record = context.refit_extension(JIGGLE_TRANSFER_KEY)
    # A read: a reopened draft's history is seeded by the first jiggle command, not here.
    history = getattr(_session(authoring), "jiggle_transfer_history", None)
    if not isinstance(history, JiggleTransferHistory):
        history = JiggleTransferHistory.from_payload(jiggle_record)
    mesh = _session(authoring).working_mesh
    part_names = list(dict.fromkeys(
        str(part.name or f"Part {index}") for index, part in enumerate(getattr(mesh, "submeshes", ()) or ())
        if index in garments))
    preview = getattr(authoring, "refit_jiggle_preview", None) or {}
    overlay = jiggle_refit_overlay(authoring)
    from cdmw.services.mesh_refit_cross_body import (
        detect_cross_body,
        rig_label,
        session_cross_body,
    )

    try:
        cross = session_cross_body(context)
    except ValueError:
        cross = None
    detected = None
    if len(bodies) == 1 and outfits:
        pair = detect_cross_body(str(outfits[0].entry.path), str(bodies[0].entry.path))
        if pair is not None:
            detected = {"source_rig": pair[0], "target_rig": pair[1],
                        "source_label": rig_label(pair[0]), "target_label": rig_label(pair[1])}
    hiding_record = context.refit_extension(BODY_HIDING_KEY)
    tags = getattr(authoring, "refit_shrink_tags", None)
    return {
        "available": not reason, "reason": reason, "experimental": True,
        "body": str(bodies[0].entry.path) if len(bodies) == 1 else "",
        "outfits": [str(asset.entry.path) for asset in outfits],
        "cross_body": {
            "settings": cross.to_dict() if cross is not None else None,
            "label": (f"{rig_label(cross.source_rig)} to {rig_label(cross.target_rig)}" if cross is not None else ""),
            "detected": detected,
        },
        "jiggle_transfer": {
            "settings": jiggle_record, "can_undo": history.can_undo, "can_redo": history.can_redo,
            "part_names": part_names,
            "summary": str(preview.get("summary", "") or ""), "error": str(preview.get("error", "") or ""),
            "notes": list(preview.get("notes", ()) or ()),
            "stale": bool(overlay and overlay.get("stale")),
        },
        "body_hiding": {
            "choice": hiding_record, "tags": tags, "conflict_warning": CONFLICT_WARNING,
            "tags_error": str(getattr(authoring, "refit_shrink_tags_error", "") or ""),
        },
        "batch": {"outfits": [str(item.entry.path) for item in getattr(authoring, "refit_batch_outfits", None) or ()]},
    }


# ----- commands ----------------------------------------------------------------------------------


def _jiggle_command(authoring, args: Mapping[str, Any], stop_event) -> dict[str, Any]:
    from cdmw.services import mesh_service_morph_jiggle as jiggle

    action = str(args.get("action", "") or "")
    if action not in JIGGLE_ACTIONS:
        raise RefitExtensionError(f"Unknown jiggle transfer action {action!r}.")
    _context(authoring)
    service, sid = authoring.shadow_service, authoring.shadow_session_id
    if action == "apply":
        try:
            settings = JiggleTransferSettings.from_dict({"version": 1, **dict(args.get("settings") or {})})
        except (TypeError, ValueError) as exc:
            raise RefitExtensionError(str(exc)) from None
        current = jiggle.apply_session_jiggle_transfer(service, sid, settings)
    elif action == "undo":
        current = jiggle.undo_session_jiggle_transfer(service, sid)
    elif action == "redo":
        current = jiggle.redo_session_jiggle_transfer(service, sid)
    elif action == "restore":
        current = jiggle.restore_session_original_jiggle(service, sid)
    else:
        current = jiggle.session_history(service, sid).current
        if current is None:
            raise RefitExtensionError("Apply a jiggle transfer before previewing it.")
    _store_preview(authoring, current, stop_event)
    preview = getattr(authoring, "refit_jiggle_preview", None) or {}
    return {"jiggle_transfer": None if current is None else current.to_dict(),
            "summary": preview.get("summary", ""), "error": preview.get("error", "")}


def _game_root(context):
    from cdmw.domain.archives.filters import archive_entry_game_root
    from cdmw.services.local_mesh_source import is_local_mesh_entry

    for asset in context.assets:
        if is_local_mesh_entry(asset.entry):
            continue
        if getattr(asset.entry, "pamt_path", None):
            return archive_entry_game_root(asset.entry)
    raise RefitExtensionError("The shipped shrink tags are read from the mounted game, which this outfit is not from.")


def _load_shrink_tags(authoring, context, stop_event) -> list[dict[str, Any]]:
    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.core.equipment_visibility import SHRINK_PATH, shrink_rules
    from cdmw.domain.mesh.body_hiding import grouped_shrink_tags
    from cdmw.services.mesh_layer_visibility import mounted_entries

    key = SHRINK_PATH.casefold()
    found = mounted_entries(_game_root(context), lambda path: path == key, stop_event=stop_event)
    if key not in found:
        raise RefitExtensionError(f"The mounted game has no {SHRINK_PATH}.")
    rules = shrink_rules(read_archive_entry_data(found[key], stop_event)[0])
    return [{"group": group, "tags": [{"tag": rule.name, "hides": list(rule.receivers)} for rule in members]}
            for group, members in grouped_shrink_tags(rules)]


def _body_hiding_command(authoring, args: Mapping[str, Any], stop_event) -> dict[str, Any]:
    from cdmw.services.mesh_refit_extensions import set_session_extension

    action = str(args.get("action", "") or "")
    if action not in BODY_HIDING_ACTIONS:
        raise RefitExtensionError(f"Unknown body hiding action {action!r}.")
    context = _context(authoring)
    service, sid = authoring.shadow_service, authoring.shadow_session_id
    if action == "load_tags":
        try:
            authoring.refit_shrink_tags = _load_shrink_tags(authoring, context, stop_event)
            authoring.refit_shrink_tags_error = ""
        except (RefitExtensionError, ValueError, OSError) as exc:
            authoring.refit_shrink_tags_error = str(exc)
        return {"tags": getattr(authoring, "refit_shrink_tags", None)}
    if action == "clear":
        set_session_extension(service, sid, BODY_HIDING_KEY, None)
        return {"body_hiding": None}
    raw = dict(args.get("choice") or {})
    try:
        choice = BodyHidingChoice.from_dict({"version": 1, **raw})
    except (TypeError, ValueError) as exc:
        raise RefitExtensionError(str(exc)) from None
    tags = getattr(authoring, "refit_shrink_tags", None)
    if tags is not None and choice.tag not in {row["tag"] for group in tags for row in group["tags"]}:
        raise RefitExtensionError(f"{choice.tag} is not a shipped shrink tag.")
    set_session_extension(service, sid, BODY_HIDING_KEY, choice.to_dict())
    return {"body_hiding": choice.to_dict()}


def _port_command(authoring, args: Mapping[str, Any]) -> dict[str, Any]:
    from cdmw.domain.mesh.cross_body import CrossBodySettings
    from cdmw.services.mesh_refit_cross_body import session_cross_body
    from cdmw.services.mesh_refit_extensions import set_session_extension

    action = str(args.get("action", "") or "")
    if action not in PORT_ACTIONS:
        raise RefitExtensionError(f"Unknown port action {action!r}.")
    context = _context(authoring)
    service, sid = authoring.shadow_service, authoring.shadow_session_id
    if action == "clear":
        set_session_extension(service, sid, CROSS_BODY_KEY, None)
        return {"cross_body": None}
    if action == "strict":
        settings = session_cross_body(context)
        if settings is None:
            raise RefitExtensionError("Choose a cross-body port first.")
        settings = replace(settings, strict_palette=bool(args.get("strict", True)))
        set_session_extension(service, sid, CROSS_BODY_KEY, settings.to_dict())
        return {"cross_body": settings.to_dict()}
    if args.get("_cancelled"):
        return {"cross_body": None if session_cross_body(context) is None else session_cross_body(context).to_dict(),
                "cancelled": True}
    record = args.get("_cross_body")
    if not isinstance(record, Mapping):
        raise RefitExtensionError("Cross-Body Port is chosen in CDMW's Port Outfit window.")
    settings = CrossBodySettings.from_dict(dict(record))
    set_session_extension(service, sid, CROSS_BODY_KEY, settings.to_dict())
    return {"cross_body": settings.to_dict()}


def _batch_outfits(authoring) -> list:
    outfits = getattr(authoring, "refit_batch_outfits", None)
    if outfits is None:
        outfits = []
        authoring.refit_batch_outfits = outfits
    return outfits


def _batch_command(authoring, args: Mapping[str, Any], stop_event) -> dict[str, Any]:
    """The batch's outfit list lives here; the tab starts, cancels and reveals (``_prepared``)."""
    from cdmw.domain.mesh.refit_batch import MAX_BATCH_OUTFITS

    action = str(args.get("action", "") or "")
    if action not in BATCH_ACTIONS:
        raise RefitExtensionError(f"Unknown batch action {action!r}.")
    outfits = _batch_outfits(authoring)
    if action in {"start", "cancel", "show_flagged"}:
        if not args.get("_prepared"):
            raise RefitExtensionError("The batch queue is run by CDMW; its Morph & Refit page starts it.")
        return {"batch_outfits": [str(item.entry.path) for item in outfits]}
    if action == "clear":
        outfits.clear()
    elif action == "remove":
        index = args.get("index")
        if type(index) is not int or not 0 <= index < len(outfits):
            raise RefitExtensionError("Choose an outfit in the batch list to remove.")
        del outfits[index]
    else:  # add_outfit
        if not args.get("_prepared") or args.get("_outfit_entry") is None:
            raise RefitExtensionError("Outfits are added with CDMW's archive picker.")
        from cdmw.services.archive_read_service import read_archive_entry_data
        from cdmw.services.mesh_refit_batch import RefitBatchOutfit

        entry = args["_outfit_entry"]
        path = str(entry.path)
        if not path.casefold().endswith(".pac"):
            raise RefitExtensionError("A batch refits PAC outfits.")
        context = _context(authoring)
        if path.casefold() in {str(item.entry.path).casefold() for item in outfits}:
            raise RefitExtensionError(f"{path} is already in the batch.")
        bodies, _outfits, _garments = _bodies_and_garments(context, _morph_state(authoring))
        if any(path.casefold() == str(body.entry.path).casefold() for body in bodies):
            raise RefitExtensionError("The Fit body cannot also be a batch outfit.")
        if len(outfits) >= MAX_BATCH_OUTFITS:
            raise RefitExtensionError(f"A batch holds at most {MAX_BATCH_OUTFITS} outfits.")
        data = read_archive_entry_data(entry, stop_event)[0]
        outfits.append(RefitBatchOutfit(entry, data, args.get("_outfit_dependencies")))
    return {"batch_outfits": [str(item.entry.path) for item in outfits]}


def run_command(authoring, command: str, args: Mapping[str, Any], stop_event=None) -> dict[str, Any]:
    if command == "refit_jiggle_transfer":
        return _jiggle_command(authoring, args, stop_event)
    if command == "refit_body_hiding":
        return _body_hiding_command(authoring, args, stop_event)
    if command == "refit_port_outfit":
        return _port_command(authoring, args)
    if command == "refit_batch":
        return _batch_command(authoring, args, stop_event)
    raise RefitExtensionError(f"Unknown Morph & Refit command {command!r}.")


__all__ = [
    "COMMANDS", "RefitExtensionError", "compute_jiggle_preview", "jiggle_refit_overlay",
    "refit_extensions_ui_state", "run_command",
]
