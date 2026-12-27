"""New-guide controls through the existing shadow replacement transaction."""

from __future__ import annotations

from collections import Counter
from dataclasses import replace

from cdmw.domain.mesh.cloth_guides import PacClothGuideRule
from cdmw.modding.pac_cloth import pac_cloth_lods
from cdmw.modding.pac_cloth_guide_builder import guide_creation_layout
from cdmw.services.mesh_replacement_import import commit_replacement, initial_replacement_state, mesh_with_part_ids
from cdmw.services.mesh_rust_cloth_paint import part_pinned_points


def authored_cloth_source(authoring, session):
    """Retain generated and transferred bindings even when an influence rule disables them.

    This runs on the existing host worker. Cache the output and parsed LOD0 by
    mesh revision; UI state and the decoded preview share that one immutable copy.
    """
    state = session.replacement_state
    if (not state or not any(p.included and (p.cloth_guides or p.transfer_cloth) for p in state.parts)
            or authoring.replacement_comparison == "original"):
        return session.original_data, None
    key = _guide_output_key(session)
    cached = authoring.cloth_guide_output_cache
    if cached is None or cached[0] != key:
        from cdmw.services.mesh_replacement_output import prepare_replacement_output
        snapshot = authoring.shadow_service.capture_export_snapshot(authoring.shadow_session_id)
        try:
            if any(p.cloth is not None for p in state.parts):
                base = replace(state, parts=tuple(replace(p, cloth=None) for p in state.parts))
                output = prepare_replacement_output(replace(snapshot, replacement_state=base))
            else:
                # Without an influence rule this is the output the change was just proved with.
                output = authoring.shadow_service._replacement_output_for_snapshot(snapshot)
            authoring.cloth_guide_output_cache = (key, output.data, pac_cloth_lods(output.data)[0].submeshes,
                                                  output.guide_report)
        except ValueError as exc:
            # A refused build stays refused until the mesh or the rules change; every
            # state refresh asks again, so keep the answer instead of rebuilding.
            authoring.cloth_guide_output_cache = (key, None, str(exc), None)
    cached = authoring.cloth_guide_output_cache
    if cached[1] is None:
        raise ValueError(cached[2])
    return cached[1:3]


def _guide_output_key(session):
    return (session.revision, session.material_generation, id(session.original_data), session.replacement_state)


def _skipped_triangles(authoring, session):
    """What the last guide build of this exact state left out, per part (from the cache)."""
    cached = authoring.cloth_guide_output_cache
    report = cached[3] if cached and len(cached) > 3 and cached[0] == _guide_output_key(session) else None
    return [{"part": row.part, "lod": row.lod, "collapsed": row.collapsed, "flat": row.flat}
            for row in getattr(report, "skipped", ())]


def guide_authoring_ui_state(authoring, replacement):
    session = authoring.shadow_service._session(authoring.shadow_session_id)
    state = session.replacement_state
    saved = {p.part_id: p for p in state.parts} if state else {}
    reason = replacement["reason"]
    if session.mesh_format != "pac" or session.hair_state is not None:
        reason = "New cloth guides work on .pac models opened from the game, and not while Hair Tools is in use."
    rows, palette, levels = [], (), ()
    cache = authoring.cloth_guide_layout_cache
    if not reason:
        if cache is None or cache[0] is not session.original_data:
            try:
                layout = guide_creation_layout(session.original_data)
                cache = (session.original_data, layout, "")
            except ValueError as exc:
                cache = (session.original_data, None, str(exc))
            authoring.cloth_guide_layout_cache = cache
        reason = cache[2]
        if not reason:
            _, _, palette, levels = cache[1]
            hashes = Counter(bone.name_hash for bone in getattr(session.skeleton, "bones", ()))
            retained = any(p.cloth_guides and p.cloth_guides.bone_palette == palette for p in saved.values())
            if not retained and any(hashes[value] != 1 for value in palette):
                reason = "Attach the matching skeleton before creating guides on its existing bones."
            appearance = state.neutral_appearance if state else authoring.neutral_appearance
            displayed = appearance.to_neutral(levels[0]) if appearance else levels[0]
            for part in replacement["parts"]:
                binding = saved.get(part["id"])
                index = binding.target_index if binding else part["index"]
                if not 0 <= index < len(displayed.submeshes):
                    continue
                points = displayed.submeshes[index].vertices
                live = part_pinned_points(session, part["index"])
                rule = binding.cloth_guides if binding else None
                saved_pins = rule.pinned_points if rule else ()
                rows.append({**part, "lod_vertices": [len(level.submeshes[index].vertices) for level in levels],
                    "pinned_count": len(live),
                    # The rule holds the pins as they were when the guides were made.
                    "rule_pinned_count": len(saved_pins),
                    "pins_changed": bool(live and saved_pins and set(live) != set(saved_pins)),
                    "min_y": min((p[1] for p in points), default=0.0),
                    "max_y": max((p[1] for p in points), default=0.0),
                    # The pin positions stay out of the state payload; the count above is enough.
                    "rule": {"source_lod": rule.source_lod, "fixed_above": rule.fixed_above,
                             "reduce_skinning": rule.reduce_skinning, "pins": bool(saved_pins)} if rule else None})
    return {"available": not reason, "reason": reason, "parts": rows,
            "lod_count": len(levels), "guide_limit": 1024,
            "active": any(p.cloth_guides is not None for p in saved.values()),
            "skipped_triangles": _skipped_triangles(authoring, session) if not reason else []}


def set_guide_rule(authoring, snapshot, args, *, entry, dependencies, stop_event):
    from cdmw.services.mesh_rust_replacement import replacement_ui_state
    ui = guide_authoring_ui_state(authoring, replacement_ui_state(authoring))
    reset = args.get("reset", False)
    if type(reset) is not bool:
        raise ValueError("Invalid guide reset request.")
    keys = args.get("part_ids")
    if (not isinstance(keys, (list, tuple)) or not keys
            or any(not isinstance(key, str) for key in keys) or len(set(keys)) != len(keys)):
        raise ValueError("Choose unique included parts for guide creation.")
    if not ui["available"]:
        raise ValueError(ui["reason"])
    available = {part["id"] for part in ui["parts"] if part["included"] or reset and part["rule"]}
    if not set(keys) <= available:
        raise ValueError("Choose included parts for guide creation.")
    allowed = {"part_ids", "reset"} if reset else {"part_ids", "source_lod", "fixed_above", "reduce_skinning", "use_pins"}
    if set(args) - allowed - {"_archive_entry", "_archive_dependencies"}:
        raise ValueError("Invalid guide creation request.")
    use_pins = args.get("use_pins", False)
    if type(use_pins) is not bool:
        raise ValueError("Choose whether painted pins hold the guides.")
    state = snapshot.replacement_state or initial_replacement_state(snapshot, entry, dependencies)
    rules = {}
    if not reset:
        _, _, palette, _ = guide_creation_layout(snapshot.original_data)
        session = authoring.shadow_service._session(authoring.shadow_session_id)
        rows = {part["id"]: part for part in ui["parts"]}
        saved = {p.part_id: p.cloth_guides for p in state.parts if p.cloth_guides}
        for key in keys:
            pins = part_pinned_points(session, rows[key]["index"]) if use_pins else ()
            if use_pins and not pins and key in saved:
                # A reopened draft keeps the pins in its rule even when the mesh no longer carries them.
                pins = saved[key].pinned_points
            if use_pins and not pins:
                raise ValueError(f"{rows[key].get('name') or key} has no painted pins. Paint pins on it, "
                                 "or pin the guides by height.")
            rules[key] = PacClothGuideRule(args.get("source_lod"), args.get("fixed_above"), palette,
                                           args.get("reduce_skinning", False), pins)
    parts = tuple(
        replace(
            p,
            cloth_guides=rules.get(p.part_id),
            cloth=None if (reset or (p.cloth is not None and p.cloth.amount == 0.0)) else p.cloth,
        )
        if p.part_id in keys else p
        for p in state.parts
    )
    if parts == state.parts:
        return authoring.shadow_service.session_view(authoring.shadow_session_id)
    state = replace(state, parts=parts, revision=state.revision + 1)
    return commit_replacement(authoring.shadow_service, snapshot, mesh_with_part_ids(snapshot, state), state,
        label="Restore source guides" if reset else "Create cloth guides", stop_event=stop_event)
