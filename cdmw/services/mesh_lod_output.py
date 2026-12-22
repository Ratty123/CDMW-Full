"""Per-export changes to a PAC's lower LODs. Never change a session or its cached rebuild."""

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


def session_pac_files(session) -> tuple[tuple[str, bytes], ...]:
    """(path, bytes) of each PAC as it was opened: one, or every file of a set."""
    context = getattr(session, "archive_refit_context", None)
    if context is not None:
        files = [(str(asset.entry.path), asset.source.original_data) for asset in context.assets]
    else:
        mesh = getattr(session, "working_mesh", None) or getattr(session, "mesh", None)
        files = [(str(getattr(mesh, "path", "") or ""), getattr(session, "original_data", b""))]
    return tuple((path, data) for path, data in files if data and data[:4] == b"PAR ")


def broken_lod_parts(session) -> tuple[str, ...]:
    """Names of the opened parts whose lower LODs an old CDMW version left as loose triangles."""
    from cdmw.modding.pac_lod_repair import pac_lod_counts

    names = []
    for _path, data in session_pac_files(session):
        try:
            rows = pac_lod_counts(data)
        except ValueError:
            continue
        names.extend(dict.fromkeys(row.name for row in rows if row.broken))
    return tuple(names)


def with_repaired_pac_lods(original_data, result, report):
    """Rebuild the broken LODs the output took over from the opened file, and account for the final bytes."""
    from cdmw.modding.mesh_importer import _diff_byte_ranges
    from cdmw.modding.pac_lod_repair import repair_edited_pac

    if (original_data or b"")[:4] != b"PAR " or (result.data or b"")[:4] != b"PAR ":
        return result, report
    try:
        data, repaired = repair_edited_pac(original_data, result.data)
    except ValueError as exc:
        # The edit itself is sound: keep it, and say what was not repaired.
        report = replace(report, export_snapshot={**report.export_snapshot, "pac_lod_repair_refused": str(exc)})
        return replace(result, report=report), report
    if not repaired:
        return result, report
    report = replace(
        report, rebuilt_asset_hash=hashlib.sha256(data).hexdigest(), rebuilt_size=len(data),
        changed_byte_ranges=_diff_byte_ranges(original_data, data), byte_identical=data == original_data,
        edited_lods=tuple(sorted(set(report.edited_lods).union(*repaired.values()))),
        export_snapshot={**report.export_snapshot,
                         "pac_repaired_lods": {str(part): list(lods) for part, lods in repaired.items()}},
    )
    return replace(result, data=data, report=report), report


def lod_repair_note(reports) -> str:
    """What the build did about broken LODs, for the user; empty when there were none."""
    snapshots = [getattr(report, "export_snapshot", None) or {} for report in reports]
    refused = next((row["pac_lod_repair_refused"] for row in snapshots if row.get("pac_lod_repair_refused")), "")
    if refused:
        return f"The broken LODs of this mesh were not rebuilt: {refused}"
    count = sum(len(row.get("pac_repaired_lods") or ()) for row in snapshots)
    if not count:
        return ""
    return (f"Rebuilt the broken LODs of {count} part(s) from the full model. "
            "The file is larger, because the full model is now used at every distance.")
