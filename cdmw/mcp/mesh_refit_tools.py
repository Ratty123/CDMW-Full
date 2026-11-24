"""``mesh_refit_*``: Morph & Refit's body sources, port, jiggle, body hiding and batch queue.

Reads change nothing. ``mesh_refit.set_settings`` and the shrink-band highlight change the
shown Mesh Editor session (the server asks first, as for every edit). ``mesh_refit.batch_start``
writes mod folders and a DMM pack outside the session, so it is an output and is approved
before it runs; nothing is ever written into the game or DMM's library.
"""

from __future__ import annotations

from pathlib import Path
import re

from cdmw.mcp.errors import INVALID_ARGUMENTS, NOT_FOUND, UNAVAILABLE, ToolError
from cdmw.mcp.names import EDIT, OUTPUT, READ
from cdmw.mcp.tools import ON_WORKER, Tool, object_schema

_RIG = {"type": "string", "minLength": 1, "maxLength": 128}
_RIG_FORM = re.compile(r"character/model/[A-Za-z0-9_]+/[A-Za-z0-9_]+\Z")
_PATH = {"type": "string", "minLength": 1, "maxLength": 512}
_QUEUE: list = []


def _normal(path) -> str:
    return str(path or "").replace("\\", "/").strip().strip("/").casefold()


def _index(call):
    return call.context.resident_index(call.cancel_event)


def _entry(index, path: str):
    rows = tuple(index.by_path.get(_normal(path), ()) or ())
    if not rows:
        raise ToolError(NOT_FOUND, f"The game archives have no file {path}; search_archive finds paths.")
    return rows[0]


def _read(entry, cancel=None) -> bytes:
    from cdmw.core.archive_extraction import read_archive_entry_data

    return read_archive_entry_data(entry, cancel)[0]


def _dependencies(index, selected):
    from cdmw.ui.archive_browser.workflow_dependencies import ArchiveWorkflowDependencyContext

    return ArchiveWorkflowDependencyContext(selected_entry=selected, entries=(selected,),
                                            entries_by_normalized_path=index.by_path,
                                            entries_by_basename=index.by_basename, remote=False)


def _session(call):
    from cdmw.mcp.mesh_shape_tools import _shown_session

    owned, parts = _shown_session(call)
    if getattr(owned, "archive_refit_context", None) is None:
        raise ToolError(UNAVAILABLE, "Load a body and garments in Morph & Refit first (mesh_panel morph_refit).")
    return owned, parts


# ----- reads -----------------------------------------------------------------------------------


def _body_sources(call) -> dict[str, object]:
    from cdmw.services.mesh_refit_body_sources import scan_dmm_body_mods

    try:
        scan = scan_dmm_body_mods(str(call.arguments.get("dmm_folder") or ""), stop_event=call.cancel_event)
    except ValueError as exc:
        raise ToolError(UNAVAILABLE, str(exc)) from None
    return {"bodies": [{"game_path": c.game_path, "mod": c.mod_title, "kind": c.mod_kind,
                        "selected_in_dmm": c.selected_in_dmm, "file": str(c.file)} for c in scan],
            "skipped": [{"mod": name, "reason": reason} for name, reason in scan.skipped],
            "note": "Read only. Load one with Load body... in Morph & Refit; it is never written into a mod."}


def _shrink_tags(call) -> dict[str, object]:
    from cdmw.core.equipment_visibility import SHRINK_PATH, shrink_rules
    from cdmw.domain.mesh.body_hiding import approximate_cover_band, grouped_shrink_tags

    index = _index(call)
    rules = shrink_rules(_read(_entry(index, SHRINK_PATH), call.cancel_event))
    return {"groups": [{"group": group, "tags": [
        {"tag": rule.name, "hides": list(rule.receivers), "approximate_band": approximate_cover_band(rule)}
        for rule in members]} for group, members in grouped_shrink_tags(rules)],
        "count": len(rules)}


def _skeleton(index, rig: str, cancel):
    from cdmw.ui.mesh_editor.archive_refit_flow import rig_skeleton

    skeleton = rig_skeleton(SimpleIndex(index), rig, lambda entry: _read(entry, cancel))
    if skeleton is None:
        raise ToolError(NOT_FOUND, f"No skeleton was found in {rig}.")
    return skeleton


class SimpleIndex:
    """The resident index as the dependency mapping ``rig_skeleton`` reads."""

    def __init__(self, index):
        self._index = index

    @property
    def entries_by_normalized_path(self):
        by_path = self._index.by_path
        keys = (by_path.candidate_keys(suffix=".pab") if hasattr(by_path, "candidate_keys")
                else (key for key in by_path if str(key).endswith(".pab")))
        return {key: by_path[key] for key in keys}


def _bone_match(call) -> dict[str, object]:
    from cdmw.services.mesh_refit_cross_body import cross_body_match

    source, target = str(call.arguments["source_rig"]), str(call.arguments["target_rig"])
    if not (_RIG_FORM.match(source) and _RIG_FORM.match(target)):
        raise ToolError(INVALID_ARGUMENTS, "Rigs are character model folders, such as character/model/1_pc/2_phw.")
    if source == target:
        raise ToolError(INVALID_ARGUMENTS, "Give two different rigs.")
    index = _index(call)
    mapping, summary = cross_body_match(_skeleton(index, source, call.cancel_event),
                                        _skeleton(index, target, call.cancel_event))
    aliases = sorted((name, other) for name, other in mapping.items() if name != other)
    return {**summary, "aliases": [{"source": a, "target": b} for a, b in aliases[:64]]}


def _settings(call) -> dict[str, object]:
    owned, _parts = _session(call)
    return {"settings": {key: value for key, value in owned.archive_refit_context.refit_extensions}}


# ----- session edits -----------------------------------------------------------------------------


def _set_settings(call) -> dict[str, object]:
    from cdmw.domain.mesh.body_hiding import BODY_HIDING_KEY, BodyHidingChoice
    from cdmw.domain.mesh.cross_body import CROSS_BODY_KEY, CrossBodySettings
    from cdmw.domain.mesh.jiggle_transfer import JIGGLE_TRANSFER_KEY, JiggleTransferSettings

    owned, _parts = _session(call)
    builders = {JIGGLE_TRANSFER_KEY: JiggleTransferSettings, BODY_HIDING_KEY: BodyHidingChoice,
                CROSS_BODY_KEY: CrossBodySettings}
    changed = {}
    context = owned.archive_refit_context
    for key, kind in builders.items():
        if key not in call.arguments:
            continue
        value = call.arguments[key]
        try:
            record = None if value is None else kind.from_dict({"version": 1, **dict(value)}).to_dict()
        except (TypeError, ValueError) as exc:
            raise ToolError(INVALID_ARGUMENTS, f"{key}: {exc}") from None
        changed[key] = record
    if not changed:
        raise ToolError(INVALID_ARGUMENTS, "Give jiggle_transfer, body_hiding or cross_body (null clears one).")
    with owned.export_lock:
        for key, record in changed.items():
            context = context.with_refit_extension(key, record)
        owned.archive_refit_context = context
        # Keep the Build Mod panel's Undo history in step with an AI connection's change.
        from cdmw.services.mesh_service_morph_jiggle import JiggleTransferHistory

        history = getattr(owned, "jiggle_transfer_history", None)
        if JIGGLE_TRANSFER_KEY in changed and isinstance(history, JiggleTransferHistory):
            record = changed[JIGGLE_TRANSFER_KEY]
            if record is None:
                history.restore()
            else:
                history.apply(JiggleTransferSettings.from_dict(record))
    return {"settings": {key: value for key, value in context.refit_extensions},
            "note": "Experimental: Build Mod applies these; Fit uses the cross-body port when it runs."}


def _highlight_shrink_band(call) -> dict[str, object]:
    """Select the body vertices a shipped tag roughly covers: the approximate viewport highlight."""
    from cdmw.core.equipment_visibility import SHRINK_PATH, shrink_rules
    from cdmw.domain.mesh.body_hiding import approximate_covered_vertices
    from cdmw.mcp.mesh_edit_tools import _send_edit, selection_payload

    owned, parts = _session(call)
    tag = str(call.arguments["tag"])
    index = _index(call)
    rules = {rule.name: rule for rule in shrink_rules(_read(_entry(index, SHRINK_PATH), call.cancel_event))}
    if tag not in rules:
        raise ToolError(NOT_FOUND, f"{tag} is not a shipped shrink tag; mesh_refit_shrink_tags lists them.")
    from cdmw.services.mesh_archive_refit import archive_refit_body_assets

    bodies = archive_refit_body_assets(owned.archive_refit_context, None) or ()
    numbers = sorted({int(n) for asset in bodies for n in asset.part_indices if 0 <= int(n) < len(parts)})
    if not numbers:
        raise ToolError(UNAVAILABLE, "No body is loaded in Morph & Refit.")
    points = [(n, v, part_vertex) for n in numbers for v, part_vertex in enumerate(parts[n].vertices)]
    covered = set(approximate_covered_vertices([p for _n, _v, p in points], rules[tag]))
    found: dict[str, list[int]] = {}
    for position, (n, v, _p) in enumerate(points):
        if position in covered:
            found.setdefault(str(n), []).append(v)
    if not found:
        return {"selected": 0, "note": f"{tag} hides no skin, so nothing on the body is highlighted."}
    result = _send_edit(call, "select", {"selection": selection_payload({"vertices": found}, parts),
                                         "operation": "replace"})
    return {**result, "selected": sum(len(rows) for rows in found.values()),
            "note": "Approximate: a height band for the tag's slot, not the game's shrink geometry."}


# ----- the batch queue ---------------------------------------------------------------------------


def _queue(call):
    from cdmw.workers.mesh_refit_batch_worker import shared_refit_batch_queue

    if _QUEUE:  # a test's stand-in
        return _QUEUE[0]
    return call.context.ui_call(shared_refit_batch_queue)


def _batch_start(call) -> dict[str, object]:
    from cdmw.domain.mesh.refit_batch import RECIPE_FORMAT, RefitBatchRecipe
    from cdmw.services.mesh_refit_batch import RefitBatchOutfit, RefitBatchRequest
    from cdmw.services.workspace_layout import workspace_paths

    a = call.arguments
    try:
        recipe = RefitBatchRecipe.from_dict({"format": RECIPE_FORMAT, **dict(a.get("recipe") or {})})
    except (TypeError, ValueError) as exc:
        raise ToolError(INVALID_ARGUMENTS, f"recipe: {exc}") from None
    index = _index(call)
    body = _entry(index, str(a["body_path"]))
    outfits = []
    for path in a["outfit_paths"]:
        call.check_cancelled()
        entry = _entry(index, str(path))
        outfits.append(RefitBatchOutfit(entry, _read(entry, call.cancel_event), _dependencies(index, entry)))
    queue = _queue(call)
    request_id = call.context.ui_call(queue.next_request_id)
    settings_file = getattr(getattr(call.context, "window", None), "settings", None)
    root = Path(getattr(settings_file, "fileName", lambda: str(Path.cwd() / "x.ini"))()).parent
    import time
    from uuid import uuid4

    # Unique per run: request ids restart with each app session.
    stamp = time.strftime("%Y%m%d-%H%M%S")
    work = workspace_paths(root)["archive_cache_root"] / "mesh_refit_batch" / f"{stamp}-{request_id}-{uuid4().hex[:6]}"
    bundle = Path(a["bundle_folder"]) / str(a.get("bundle_name") or "Refit outfits") if a.get("bundle_folder") else None
    try:
        request = RefitBatchRequest(request_id, recipe, body, _read(body, call.cancel_event), tuple(outfits), work,
                                    body_dependencies=_dependencies(index, body), bundle_root=bundle,
                                    bundle_title=str(a.get("bundle_name") or "Refit outfits"))
    except ValueError as exc:
        raise ToolError(INVALID_ARGUMENTS, str(exc)) from None

    def start():
        try:
            return queue.start(request)
        except RuntimeError as exc:
            raise ToolError(UNAVAILABLE, str(exc)) from None

    call.context.ui_call(start)
    return {"request_id": request_id, "outfits": len(outfits), "work_folder": str(work),
            "bundle": str(bundle) if bundle else "",
            "note": "Runs in the background; mesh_refit_batch_status reports each outfit as it finishes."}


def _batch_status(call) -> dict[str, object]:
    queue = _queue(call)

    def read():
        report = queue.last_report
        return {"busy": queue.busy,
                "finished": {str(index): result.to_dict() for index, result in sorted(queue.results.items())},
                "report": report.to_dict() if report is not None else None}

    return call.context.ui_call(read)


def _batch_cancel(call) -> dict[str, object]:
    queue = _queue(call)
    busy = call.context.ui_call(lambda: (queue.cancel(), queue.busy)[1])
    return {"cancelling": bool(busy), "note": "The current outfit stops before its next stage."}


def _open_flagged(call) -> dict[str, object]:
    """Open a flagged outfit of the last batch in the Mesh Editor, as Browse's Open does."""
    from dataclasses import replace

    from cdmw.mcp.mesh_tools import _open

    queue = _queue(call)
    report = call.context.ui_call(lambda: queue.last_report)
    if report is None:
        raise ToolError(UNAVAILABLE, "No batch has finished yet.")
    flagged = [result.outfit for result in report.flagged()]
    wanted = str(call.arguments.get("outfit") or (flagged[0] if flagged else ""))
    if not wanted or _normal(wanted) not in {_normal(path) for path in flagged}:
        raise ToolError(NOT_FOUND, "That outfit is not flagged in the last batch: "
                                   + (", ".join(flagged) or "nothing was flagged."))
    return {**_open(replace(call, arguments={"path": wanted})), "outfit": wanted}


_SETTINGS_SCHEMA = {
    "jiggle_transfer": {"type": ["object", "null"], "description": "strength 0-1, max_distance (m), region "
                        "all/upper/lower/selected, selected_parts, exclude_rigid, blend_bone_weights."},
    "body_hiding": {"type": ["object", "null"], "description": "tag (a shipped shrink tag); custom, add, remove "
                    "for an Advanced rule that ships partshrinkdesc.xml."},
    "cross_body": {"type": ["object", "null"], "description": "source_rig, target_rig, retarget hybrid/full, "
                   "target_weight_blend 0-1, strict_palette."},
}


def mesh_refit_tools() -> list[Tool]:
    return [
        Tool(name="mesh.refit_body_sources", family="mesh", title="List DMM body mods",
             description="Body PACs in DMM's mod library that Morph & Refit's Load body... can use (read only: "
                         "nothing is mounted or changed). 'dmm_folder' is DMM's folder when not the usual one.",
             input_schema=object_schema({"dmm_folder": {"type": "string", "maxLength": 512}}), effect=READ,
             route="service:mesh_refit_body_sources.scan_dmm_body_mods", handler=_body_sources, runs_on=ON_WORKER),
        Tool(name="mesh.refit_shrink_tags", family="mesh", title="List shipped shrink tags",
             description="The game's shipped body-hiding tags from partshrinkdesc.xml, grouped by slot, with the "
                         "layers each hides and its approximate height band.",
             input_schema=object_schema({}), effect=READ,
             route="service:equipment_visibility.shrink_rules", handler=_shrink_tags, runs_on=ON_WORKER),
        Tool(name="mesh.refit_bone_match", family="mesh", title="Compare two rigs",
             description="Cross-body bone match between two character rigs (for example character/model/1_pc/"
                         "1_phm and character/model/1_pc/2_phw): exact and alias matches, bones that fold to an "
                         "ancestor, and the proportion ratios a port warps by.",
             input_schema=object_schema({"source_rig": _RIG, "target_rig": _RIG}, ["source_rig", "target_rig"]),
             effect=READ, route="service:mesh_refit_cross_body.cross_body_match", handler=_bone_match,
             runs_on=ON_WORKER),
        Tool(name="mesh.refit_settings", family="mesh", title="Morph & Refit port settings",
             description="The shown session's experimental Morph & Refit settings: jiggle transfer, body hiding "
                         "and the cross-body port.",
             input_schema=object_schema({}), effect=READ, route="service:mesh_refit_extensions.session_extension",
             handler=_settings, runs_on=ON_WORKER),
        Tool(name="mesh.refit_set_settings", family="mesh", title="Set Morph & Refit port settings",
             description="Sets or clears (null) the shown session's jiggle transfer, body hiding or cross-body "
                         "port, as the Load body and Build Mod dialogs do. Build Mod applies them.",
             input_schema=object_schema(_SETTINGS_SCHEMA), effect=EDIT,
             route="service:mesh_refit_extensions.set_session_extension", handler=_set_settings, runs_on=ON_WORKER),
        Tool(name="mesh.refit_highlight_shrink_band", family="mesh", title="Highlight a shrink tag's cover",
             description="Selects the loaded body's vertices a shipped shrink tag roughly covers (a height band "
                         "for its slot), one History step like a selection made in the view.",
             input_schema=object_schema({"tag": {"type": "string", "minLength": 1, "maxLength": 64}}, ["tag"]),
             effect=EDIT, route="helper:cdmw_command select", handler=_highlight_shrink_band, runs_on=ON_WORKER),
        Tool(name="mesh.refit_batch_start", family="mesh", title="Batch refit outfits",
             description="Fits several archive outfits to one archive body with one recipe, off the UI thread: "
                         "each is fitted, checked (Pass, Pass with warnings, Needs manual touch-up, Failed) and "
                         "built as its own mod under CDMW's cache; with 'bundle_folder' the passing ones are also "
                         "written as one DMM pack folder there. One outfit's failure never stops the others. "
                         "'recipe': reference_body, body_weights, cross_body, jiggle_transfer, body_hiding (each "
                         "as mesh_refit_set_settings takes it, with version 1).",
             input_schema=object_schema({
                 "body_path": _PATH,
                 "outfit_paths": {"type": "array", "items": _PATH, "minItems": 1, "maxItems": 64},
                 "recipe": {"type": "object"},
                 "bundle_folder": {"type": "string", "maxLength": 512},
                 "bundle_name": {"type": "string", "maxLength": 80}}, ["body_path", "outfit_paths"]),
             effect=OUTPUT, route="worker:mesh_refit_batch_worker.RefitBatchQueue", handler=_batch_start,
             runs_on=ON_WORKER, output_folders=("bundle_folder",)),
        Tool(name="mesh.refit_batch_status", family="mesh", title="Batch refit progress",
             description="The running or last batch: each finished outfit's result, and the report with counts "
                         "and the bundle when the batch is done.",
             input_schema=object_schema({}), effect=READ, route="worker:mesh_refit_batch_worker.RefitBatchQueue",
             handler=_batch_status, runs_on=ON_WORKER),
        Tool(name="mesh.refit_batch_cancel", family="mesh", title="Cancel the batch refit",
             description="Stops the running batch before its next stage; finished outfits keep their results.",
             input_schema=object_schema({}), effect=EDIT, route="worker:mesh_refit_batch_worker.RefitBatchQueue",
             handler=_batch_cancel, runs_on=ON_WORKER),
        Tool(name="mesh.refit_open_flagged", family="mesh", title="Open a flagged outfit",
             description="Opens an outfit the last batch flagged (Needs manual touch-up or Failed) in the Mesh "
                         "Editor, as Browse Archives' Open in Mesh Editor does; without 'outfit' the first one.",
             input_schema=object_schema({"outfit": _PATH}), effect=EDIT,
             route="ui:shell._open_current_archive_mesh_editor", handler=_open_flagged, runs_on=ON_WORKER),
    ]


__all__ = ["mesh_refit_tools"]
