"""Per-export PAC shape transfer. Never change a session or its cached rebuild."""

from __future__ import annotations

from dataclasses import replace
import hashlib


def can_transfer_pac_shape(session) -> bool:
    """Cheap eligibility check for a live session or captured export snapshot."""
    base = getattr(session, "base_mesh", None)
    mesh = getattr(session, "working_mesh", None) or getattr(session, "mesh", None)
    if (getattr(base, "format", "").lower() != "pac" or mesh is None
            or getattr(session, "lod_index", 0) != 0
            or getattr(session, "archive_refit_context", None) is not None
            or getattr(session, "hair_state", None) is not None
            or getattr(session, "asset_part_inclusion", ())
            or not getattr(session, "original_data", None)):
        return False
    state = getattr(session, "replacement_state", None)
    if state is not None and (state.palette_extension or any(
            not p.included or p.source_part_ids or p.import_positions or p.excluded_island_faces
            or p.cloth_guides is not None for p in state.parts)):
        return False
    if len(base.submeshes) != len(mesh.submeshes):
        return False
    moved = False
    for p, q in zip(base.submeshes, mesh.submeshes):
        if (p.source_lod_count < 2 or p.source_vertex_stride != 40
                or len(p.vertices) != len(q.vertices) or len(p.faces) != len(q.faces)):
            return False
        moved = moved or p.vertices != q.vertices
    return moved


def with_pac_lod_shape(snapshot, result, report, *, stop_event=None):
    """Account for the final bytes in both standalone and mod reports."""
    from cdmw.modding.mesh_importer import _diff_byte_ranges
    from cdmw.modding.pac_lod_shape import transfer_pac_lod_positions

    if not can_transfer_pac_shape(snapshot) or report.topology_rebuild or report.developer_overrides:
        raise ValueError("Shape transfer requires a validated multi-LOD PAC with unchanged topology.")
    data, levels = transfer_pac_lod_positions(snapshot.original_data, result.data, stop_event=stop_event)
    report = replace(
        report, rebuilt_asset_hash=hashlib.sha256(data).hexdigest(), rebuilt_size=len(data),
        changed_byte_ranges=_diff_byte_ranges(snapshot.original_data, data),
        byte_identical=data == snapshot.original_data,
        edited_lods=tuple(sorted(set(report.edited_lods).union(levels))),
        export_snapshot={**report.export_snapshot, "pac_shape_transfer_lods": list(levels)},
    )
    return replace(result, data=data, report=report), report
