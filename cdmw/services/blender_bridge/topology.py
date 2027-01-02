"""Apply a reviewed topology change to unambiguously matched game parts."""

from __future__ import annotations

from .handoff import preferred_weight_policy
from .returns import _truncate_blender_id_name


def _part_indices(names, rows):
    if not names or len(rows) != len(names):
        return None
    if len(rows) == 1:
        return [0]
    indices = []
    for name in names:
        # Blender shortens a long name; two parts with the same start then match neither.
        matches = [i for i, row in enumerate(rows) if name and name in {
            known for key in ("mesh", "name") if row.get(key)
            for known in (row[key], _truncate_blender_id_name(str(row[key])))}]
        if len(matches) != 1 or matches[0] in indices:
            return None
        indices.append(matches[0])
    return indices


def source_targets(authoring, rows):
    """The game part ID for every sent part, including noncontiguous selections.

    A copy made in Mesh Editor is saved inside the part it was made from, so it gets that part's ID.
    """
    from cdmw.services.mesh_rust_replacement import replacement_ui_state
    from cdmw.services.mesh_single_file_rebuild import part_owner

    indices = [row.get("source_part_index", row.get("part_index")) for row in rows]
    if not indices or any(type(i) is not int or i < 0 for i in indices) or len(set(indices)) != len(indices):
        return []
    ui = replacement_ui_state(authoring)
    if not ui["available"] or max(indices) >= len(ui["parts"]):
        return []
    session = authoring.shadow_service._session(authoring.shadow_session_id)
    base, parts = session.base_mesh, session.working_mesh.submeshes
    if not ui.get("active") and base is not None:
        indices = [i if i < len(base.submeshes) else part_owner(base, parts[i]) for i in indices]
    keys = [ui["parts"][i]["id"] if i >= 0 else "" for i in indices]
    return keys if all(keys) else []


def review_topology(authoring, staged, rows, summary):
    if staged.route != "replacement" or len(staged.assets) != 1:
        return
    names = [m.get("name") for m in staged.assets[0].verification.get("meshes", ())]
    if _part_indices(names, rows) is None:
        return
    if getattr(authoring, "pending_replacement", None) is not None or not source_targets(authoring, rows):
        return
    summary["direct_topology"] = True
    summary["warnings"].append({
        "code": "TOPOLOGY",
        "text": "Apply maps the changed parts to their original materials. Compatible weights are kept. "
                "Other weights are transferred from the target. Use Import Replacement for manual mapping.",
    })


def apply_topology(authoring, staged, rows, args, batch, stop_event):
    from cdmw.services.mesh_rust_replacement import replacement_ui_state, run_replacement_command

    ui = replacement_ui_state(authoring)
    if not ui["available"] or authoring.pending_replacement is not None:
        raise ValueError(ui["reason"] or "Finish or cancel the pending import before applying Blender's return.")
    keys = source_targets(authoring, rows)
    if not keys:
        raise ValueError("The new parts need manual mapping. Continue in Import Replacement.")
    if not ui.get("active") and (args.get("_archive_entry") is None or args.get("_archive_dependencies") is None):
        raise ValueError("Open the original archive mesh to apply topology changes or continue in Import Replacement.")
    prior_notes = authoring.replacement_weight_notes
    try:
        run_replacement_command(authoring, "replacement_choose", {
            "scope": "selected", "part_ids": list(dict.fromkeys(keys)), "source_path": str(staged.assets[0].glb),
            "_archive_entry": args.get("_archive_entry"), "_archive_dependencies": args.get("_archive_dependencies"),
        }, stop_event)
        pending = authoring.pending_replacement
        mapping = _part_indices([p.name for p in pending.source.mesh.submeshes], rows)
        if mapping is None:
            raise ValueError("The new parts need manual mapping. Continue in Import Replacement.")
        view = run_replacement_command(authoring, "replacement_apply", {
            "token": pending.token, "targets": [keys[i] for i in mapping], "materials": "original",
            "weights": preferred_weight_policy(pending) or "transfer", "preserve_cloth": True,
            "_archive_source": args.get("_archive_source"), "_bridge_texture_batch": batch,
        }, stop_event)
    except Exception:
        authoring.pending_replacement = None
        authoring.replacement_weight_notes = prior_notes
        raise
    return {"session_id": view.session_id, "mesh_revision": view.revision,
            "blender_bridge": {"outcome": "applied", "seq": staged.seq, "token": staged.token}}
