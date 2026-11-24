"""3D PBR Paint inspected by numbers: read-only, nothing is painted, baked or saved.

* ``mesh.pbr_paint_state``: the shown document's 3D PBR Paint now: the session the
  Mesh Editor helper last reported (part, paint mode, the textures it writes and its UV
  overlap), whether its layers are kept in the draft, the baked Plain PBR materials
  waiting for Build Mod, and the component metadata other workflows attach to.
* ``mesh.pbr_paint_layers``: the kept layer stacks, part by part: each layer's kind,
  channels, mask, opacity and how many sparse tiles it holds, read from the editor
  session's folder (the newest) or the draft. Tile pixels are never decoded.
* ``mesh.uv_overlap``: each part's UV overlap, counted on the working mesh as the
  painter's UV G-buffer counts it, with or without a paint session.

None of them starts a paint session, a bake or a save, or writes a cache.
"""

from __future__ import annotations

from pathlib import Path

from cdmw.mcp.errors import INVALID_ARGUMENTS, NOT_FOUND, UNAVAILABLE, ToolError
from cdmw.mcp.names import READ
from cdmw.mcp.tools import ON_WORKER, Tool, object_schema

#: The overlap is counted at this size unless asked otherwise (the painter's default).
DEFAULT_OVERLAP_RESOLUTION = 512
MAX_OVERLAP_TRIANGLES = 400_000


def _tab_facts(call) -> dict[str, object]:
    """The shown document's paint facts, read on the UI thread."""

    from cdmw.mcp.mesh_tools import NO_EDITOR, _documents

    def read():
        _rows, _view, tab = _documents(call.context)
        if tab is None:
            raise ToolError(UNAVAILABLE, NO_EDITOR)
        session = getattr(tab, "standalone_rust_authoring_session", None)
        draft_root = None
        resolve = getattr(tab, "_live_texture_draft_root", None)
        if callable(resolve):
            try:
                draft_root = resolve()
            except (OSError, RuntimeError, TypeError, ValueError):
                draft_root = None
        keeper = getattr(tab, "_pbr_paint_edit_keeping", None)
        overrides = getattr(tab, "_baked_pbr_overrides", None) or {}
        return {
            "open": session is not None and not getattr(session, "closed", True),
            "ready": bool(getattr(tab, "standalone_rust_ready", False)),
            "session_root": getattr(tab, "standalone_rust_session_root", None),
            "draft_root": draft_root,
            "session_info": dict(getattr(tab, "_pbr_paint_session_info", None) or {}),
            "saves": dict(getattr(tab, "_pbr_paint_edit_info", None) or {}),
            "last_apply": dict(getattr(tab, "_pbr_paint_last_apply", None) or {}),
            "unkept": bool(keeper.unkept()) if keeper is not None else False,
            "kept_text": str(keeper.kept_text()) if keeper is not None else "",
            "baked": [{"part_index": int(getattr(ov, "part_index", index)),
                       "part_name": str(getattr(ov, "part_name", "") or ""),
                       "material_name": str(getattr(ov, "material_name", "") or ""),
                       "resolution": int(getattr(ov, "resolution", 0) or 0),
                       "maps": [name for name, attr in (("base_color", "base_color_rgba"), ("material", "material_rgba"),
                                                        ("normal", "normal_rgba"), ("emissive", "emissive_rgba"))
                                if getattr(ov, attr, None) is not None],
                       "cutout_alpha": bool(getattr(ov, "has_cutout_alpha", False))}
                      for index, ov in sorted(overrides.items())],
        }

    return call.context.ui_call(read)


def _folder(path: object) -> Path | None:
    try:
        return Path(path) if path is not None and Path(path).is_dir() else None
    except (OSError, TypeError, ValueError):
        return None


def _state(call) -> dict[str, object]:
    from cdmw.services.mesh_pbr_paint_edit import pbr_paint_edit_hooks, summarize_pbr_paint_edit

    facts = _tab_facts(call)
    call.check_cancelled()
    session_root, draft_root = _folder(facts["session_root"]), _folder(facts["draft_root"])
    in_session = summarize_pbr_paint_edit(session_root)
    in_draft = summarize_pbr_paint_edit(draft_root)
    hooks = pbr_paint_edit_hooks(draft_root)
    if in_draft.parts and not facts["unkept"]:
        kept = "kept"
    elif in_session.parts or facts["unkept"]:
        kept = "not_kept" if draft_root is None else "keeping"
    else:
        kept = "none"
    info = facts["session_info"]
    return {
        "editor_open": facts["open"], "ready": facts["ready"],
        "paint_session": info or None,
        "layers": {"state": kept, "text": facts["kept_text"],
                   "parts_in_session": len(in_session.parts), "parts_in_draft": len(in_draft.parts),
                   "draft": str(draft_root) if draft_root is not None else "",
                   "last_saves": facts["saves"]},
        "baked_materials": facts["baked"],
        "last_apply": facts["last_apply"] or None,
        "component": dict(hooks.component) or None,
        "baked_textures": [dict(row) for row in hooks.baked_textures],
        "local_cache": {"files": in_draft.cache_files + in_session.cache_files,
                        "bytes": in_draft.cache_bytes + in_session.cache_bytes, "portable": False},
    }


def _layers(call) -> dict[str, object]:
    from cdmw.services.mesh_pbr_paint_edit import summarize_pbr_paint_edit

    facts = _tab_facts(call)
    call.check_cancelled()
    session_root, draft_root = _folder(facts["session_root"]), _folder(facts["draft_root"])
    wanted = call.arguments.get("part")
    parts: dict[str, dict[str, object]] = {}
    totals: dict[str, int] = {}
    # The draft first, then the session, whose copy of a part is the newer.
    for where, root in (("draft", draft_root), ("session", session_root)):
        summary = summarize_pbr_paint_edit(root)
        totals[f"{where}_tile_files"] = summary.tile_files
        totals[f"{where}_tile_bytes"] = summary.tile_bytes
        for part in summary.parts:
            if wanted is not None and part.part_index != int(wanted):
                continue
            parts[part.key] = {
                "key": part.key, "from": where, "part": part.part_index, "name": part.part_name,
                "material": part.material_name, "paint_mode": part.paint_mode, "mask_channel": part.mask_channel,
                "resolution": part.resolution, "lod": part.lod, "active_layer": part.active_layer_id,
                "tiles": part.tile_count, "needs_baked_maps": part.needs_baked_maps,
                "problem": part.problem or None,
                "layers": [{"id": layer.id, "name": layer.name, "kind": layer.kind, "visible": layer.visible,
                            "opacity": round(layer.opacity, 4), "channels": list(layer.channels),
                            "mask": layer.mask or None, "tiles": layer.tiles} for layer in part.layers],
            }
    if wanted is not None and not parts:
        raise ToolError(NOT_FOUND, f"No 3D PBR Paint layers are kept for part {int(wanted)}.")
    return {"parts": sorted(parts.values(), key=lambda row: (int(row["part"]), str(row["key"]))), **totals}


def _overlap(call) -> dict[str, object]:
    import numpy as np

    from cdmw.domain.textures.uv_wireframe_and_dilation import compute_uv_overlap
    from cdmw.mcp.mesh_tools import NO_EDITOR, NOT_READY, _session_of

    _facts, session = _session_of(call)
    if session is None:
        raise ToolError(UNAVAILABLE, NO_EDITOR)
    a = call.arguments
    resolution = int(a.get("resolution") or DEFAULT_OVERLAP_RESOLUTION)
    if not 16 <= resolution <= 2048:
        raise ToolError(INVALID_ARGUMENTS, "Give a resolution from 16 to 2048.")
    try:
        mesh = session.shadow_service.working_mesh(session.shadow_session_id)
    except (KeyError, RuntimeError) as exc:
        raise ToolError(UNAVAILABLE, str(exc) or NOT_READY) from None
    parts = list(getattr(mesh, "submeshes", ()) or ())
    wanted = a.get("part")
    if wanted is not None and not 0 <= int(wanted) < len(parts):
        raise ToolError(NOT_FOUND, f"The mesh has parts 0 to {len(parts) - 1}.")
    rows = []
    for index, part in enumerate(parts):
        if wanted is not None and index != int(wanted):
            continue
        call.check_cancelled()
        row: dict[str, object] = {"part": index, "name": str(part.name or ""), "material": str(part.material or ""),
                                  "triangles": len(part.faces)}
        if not part.uvs or not part.faces:
            rows.append({**row, "note": "This part has no UVs or no triangles."})
            continue
        if len(part.faces) > MAX_OVERLAP_TRIANGLES:
            rows.append({**row, "note": f"More than {MAX_OVERLAP_TRIANGLES} triangles: not counted here."})
            continue
        result = compute_uv_overlap(resolution, resolution, np.asarray(part.uvs, dtype=np.float32)[:, :2],
                                    np.asarray(part.faces, dtype=np.int64))
        rows.append({**row, "claimed_texels": result.claimed_texels, "overlap_texels": result.overlap_texels,
                     "mirrored_texels": result.mirrored_texels, "max_claims": result.max_claims,
                     "overlap_fraction": round(result.overlap_fraction, 6), "has_overlap": result.has_overlap})
    return {"resolution": resolution, "parts": rows,
            "note": "Counted per part on the working mesh as 3D PBR Paint's UV G-buffer counts it: a texel claimed by "
                    "two or more triangles is painted on every surface that uses it."}


def mesh_pbr_paint_tools() -> list[Tool]:
    part = {"type": "integer", "minimum": 0, "maximum": 4095}
    return [
        Tool(name="mesh.pbr_paint_state", family="mesh", title="3D PBR Paint state",
             description="The shown document's 3D PBR Paint: the paint session the Mesh Editor last reported (part, "
                         "paint mode, the textures it writes, its UV overlap), whether its layers are kept in the "
                         "draft ('kept', 'keeping', 'not_kept' before the first Finish, or 'none'), the baked Plain "
                         "PBR materials waiting for Build Mod, the pbr_paint_edit component's portable files and "
                         "the regenerable local cache (never part of the component). Read-only.",
             input_schema=object_schema(), effect=READ, route="service:mesh_pbr_paint_edit.summarize_pbr_paint_edit",
             handler=_state, runs_on=ON_WORKER),
        Tool(name="mesh.pbr_paint_layers", family="mesh", title="3D PBR Paint layers",
             description="The kept 3D PBR Paint layer stacks, part by part ('part' picks one): each layer's id, name, "
                         "kind (paint or fill), visibility, opacity, channels, mask and sparse tile count, and each "
                         "part's paint mode and resolution, from the editor session's folder (newest) or the draft. "
                         "Tile pixels are not read. Read-only.",
             input_schema=object_schema({"part": part}), effect=READ,
             route="service:mesh_pbr_paint_edit.read_kept_parts", handler=_layers, runs_on=ON_WORKER, paged="parts"),
        Tool(name="mesh.uv_overlap", family="mesh", title="UV overlap by part",
             description="Each part's UV overlap on the working mesh ('part' picks one), counted at 'resolution' "
                         "(default 512) as 3D PBR Paint's UV G-buffer counts it: texels claimed, texels claimed by "
                         "two or more triangles, texels shared by a mirrored island, and the most claims on one "
                         "texel. Works without a paint session. Read-only.",
             input_schema=object_schema({"part": part,
                                         "resolution": {"type": "integer", "minimum": 16, "maximum": 2048,
                                                        "default": DEFAULT_OVERLAP_RESOLUTION}}),
             effect=READ, route="service:uv_wireframe_and_dilation.compute_uv_overlap", handler=_overlap,
             runs_on=ON_WORKER, paged="parts"),
    ]


__all__ = ["mesh_pbr_paint_tools"]
