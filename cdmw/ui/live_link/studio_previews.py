"""What each studio sends with "Preview in Live Edit".

Every provider runs on the UI thread and only captures: immutable copies of the document,
the plan the studio already makes for its own output, a file path. The returned
:class:`~cdmw.services.live_link_service.PreviewSpec` does the slow part (encoding DDS,
reading files) in ``prepare`` on the preview lane. A provider that cannot describe the
current edit returns a sentence saying why; nothing is sent then.

- Mesh Editor: the painted (#8c) material, through the same ``.pac_xml`` rewrite and custom
  DDS maps Build Mod writes (:func:`cdmw.services.mesh_pbr_paint_output.plan_baked_pbr_material_outputs`
  and ``encode_baked_pbr_material_outputs``), staged as a loose mod. ``pbr_paint_edit_hooks``
  says whether a baked paint exists. No Rust helper file is involved.
- Texture Editor: the edited texture as DDS at its archive path, as a loose mod.
- Create New Item: the imported model file (GLB or ZIP), as a model.
- Placement & Animations: Draw / Stow the current weapon.
"""

from __future__ import annotations

import dataclasses
import secrets
from pathlib import Path, PurePosixPath

from cdmw.services.live_link_service import PreviewSpec

SINGLE_FILE_MODELS = (".glb", ".zip")


def _focused_fence() -> tuple[str, str]:
    """(source hash, archive path) of the item Live Edit has focused. A preview names the item it was
    made for; Live Edit refuses it when another item is focused by the time it arrives."""

    from cdmw.ui.live_link.hub import live_link_hub

    focused = live_link_hub().snapshot.focused or {}
    return str(focused.get("source_hash", "") or ""), str(focused.get("archive_path", "") or "")


def _same_path(left: str, right: str) -> bool:
    def key(value: str) -> str:
        return str(value or "").replace("\\", "/").strip("/").casefold()

    return key(left) == key(right)


def mesh_painted_material_spec(tab) -> PreviewSpec | str:
    from cdmw.services.mesh_pbr_paint_edit import pbr_paint_edit_hooks

    draft_root = tab._live_texture_draft_root() if hasattr(tab, "_live_texture_draft_root") else None
    hooks = pbr_paint_edit_hooks(draft_root)
    if not hooks.baked_textures and not getattr(tab, "_baked_pbr_overrides", None):
        return "Paint a material in the Mesh Editor and bake it first; there is no painted material to preview."
    plan = tab._baked_pbr_plan() if hasattr(tab, "_baked_pbr_plan") else None
    if plan is None or not plan.outputs:
        return "The painted material has no part CDMW can write for this model."
    if plan.blocked:
        return "The painted material cannot be previewed: " + "; ".join(plan.blocked)
    fence, focused_path = _focused_fence()
    target = tab._current_target_entry() if hasattr(tab, "_current_target_entry") else None
    model_path = str(getattr(target, "path", "") or "")
    if model_path and focused_path and not _same_path(model_path, focused_path):
        return (f"Live Edit has {focused_path} focused, but this document is {model_path}. Focus the same item in "
                "Live Edit's editor, then preview again.")

    def prepare(work: Path, stop_event):
        from cdmw.services.mesh_pbr_paint_output import encode_baked_pbr_material_outputs

        patches, additions = encode_baked_pbr_material_outputs(plan, work, stop_event=stop_event)
        return ([(str(patch.entry.path), patch.payload_data) for patch in patches]
                + [(str(addition.path), addition.payload_data) for addition in additions])

    return PreviewSpec("import", {}, label="painted material", source_hash=fence, stage="mod", prepare=prepare)


def mesh_geometry_spec(tab) -> PreviewSpec | str:
    """The Mesh Editor's working mesh with the user's edits, as the game files Build Mod writes.

    Host-side only: the editor's shadow session (where unfinished edits live) or the document's
    own session is snapshotted and rebuilt in memory by the exact game-asset writer
    (``capture_export_snapshot`` + ``rebuild_result_from_snapshot``, as Finish validates). The
    .pac and its companions (.pac_xml, DDS for colours, glass and glow) are staged as a loose mod;
    nothing is published, saved as a draft or written to an archive. No Rust helper file is involved.
    """

    fence, focused_path = _focused_fence()
    target = tab._current_target_entry() if hasattr(tab, "_current_target_entry") else None
    if target is None:
        return "Open a game model in the Mesh Editor first."
    model_path = str(getattr(target, "path", "") or "")
    if focused_path and not _same_path(model_path, focused_path):
        return (f"Live Edit has {focused_path} focused, but this document is {model_path}. Focus the same item in "
                "Live Edit's editor, then preview again.")
    session = getattr(tab, "standalone_rust_authoring_session", None)
    if session is not None and not getattr(session, "closed", False):
        service, session_id, shadow = session.shadow_service, session.shadow_session_id, True
    else:
        controller = getattr(tab, "standalone_controller", None)
        service = getattr(controller, "mesh_service", None)
        session_id = getattr(controller, "active_session_id", None)
        shadow = False
    if service is None or session_id is None:
        return "The Mesh Editor has no editing session for this model yet."

    def prepare(_work: Path, stop_event):
        snapshot = service.capture_export_snapshot(session_id, stop_event=stop_event)
        if shadow:
            snapshot = session._source_coordinate_snapshot(snapshot)
        if snapshot.archive_refit_context is not None:
            from cdmw.services.mesh_archive_refit import archive_refit_snapshots

            parts = [(str(entry.path), component) for entry, component in archive_refit_snapshots(snapshot)]
        else:
            parts = [(model_path, snapshot)]
        files: list[tuple[str, bytes]] = []
        for game_path, component in parts:
            result, _report = service.rebuild_result_from_snapshot(component)
            files.append((game_path, bytes(result.data)))
            files.extend((str(companion.path), bytes(companion.data)) for companion in getattr(result, "companion_files", ()))
        return files

    from cdmw.services.mesh_rust_rig_tools import pose_preview_active

    # The snapshot is the working mesh: a Rig page pose test is never staged, only the bind pose.
    posed = pose_preview_active(service, session_id)
    pose = " (bind pose)" if posed else ""
    if posed and shadow:
        show_bind_pose_before_staging(tab)
    return PreviewSpec("import", {}, label=f"geometry {PurePosixPath(model_path).name}{pose}", source_hash=fence,
                       stage="mod", prepare=prepare)


BIND_POSE_NOTE = ("Live Edit gets the bind pose, so the Rig page's pose preview was switched off. Turn Pose "
                  "preview back on to see the pose again; the pose and clip are kept.")


def show_bind_pose_before_staging(tab) -> bool:
    """Switch the Rig page's pose preview off, so the editor shows what Live Edit is sent.

    Sent through the Mesh Editor helper, as its Pose preview checkbox sends it, so the helper's
    display follows; a helper busy with a clip frame does it when that frame lands. The pose and
    any clip stay, paused, for Pose preview to bring back. A helper without the Rig tools
    (``host_rig_tools_v1``) keeps its pose on screen; the staged file is the bind pose either way.
    UI thread only. Returns whether the helper was asked.
    """
    from cdmw.services.mesh_rust_contract import RUST_HOST_RIG_TOOLS_CAPABILITY

    if RUST_HOST_RIG_TOOLS_CAPABILITY not in tuple(getattr(tab, "standalone_rust_capabilities", ()) or ()):
        return False
    from cdmw.automation.authoring_commands import _send

    try:
        sent = _send(tab, "rig_pose_preview", {"enabled": False})
    except Exception:  # noqa: BLE001 - staging goes ahead; the bytes are the bind pose either way
        return False
    if sent:
        signal = getattr(tab, "status_message_requested", None)
        if signal is not None:
            signal.emit(BIND_POSE_NOTE, False)
    return sent


def mesh_original_spec(_tab=None) -> PreviewSpec:
    """Live Edit's own route back to the item's game model (its "Use game item")."""

    fence, _focused_path = _focused_fence()
    return PreviewSpec("original", {"instance": "focused"}, label="original model", source_hash=fence)


def speed_spec(workspace) -> PreviewSpec | str:
    """Speed & Prefabs' open set and factors, as Live Edit's speed page sends them (clip -> factor)."""

    chart = getattr(workspace, "_chart", None) if workspace is not None else None
    if chart is None:
        return "Open an action chart set in Speed & Prefabs first; its factors are what Live Edit previews."
    factors = workspace.factors()
    clips: dict[str, float] = {}
    for move in getattr(chart, "moves", ()):
        _source, value = factors.factor_source(move.clip, move.kind)
        if abs(float(value) - 1.0) > 1e-3:
            clips[str(move.clip)] = round(float(value), 2)
    if not clips and abs(float(factors.set) - 1.0) <= 1e-3:
        return "Every factor is 1, so there is nothing to preview. Change a factor in Speed & Prefabs first."
    if not clips:
        clips = {str(move.clip): 1.0 for move in list(getattr(chart, "moves", ()))[:1]}
    if len(clips) > 512:
        return "Live Link previews at most 512 changed clips at once."
    return PreviewSpec("speed_live", {"path": str(chart.path), "factors": clips, "rate_factor": round(float(factors.set), 2)},
                       label=f"move speed {PurePosixPath(str(chart.path)).name}")


def texture_spec(tab) -> PreviewSpec | str:
    from cdmw.app.app_folder import workspace_temp_folder
    from cdmw.ui.texture_workflow.editor_export_tasks import (
        copy_texture_editor_layer_pixels,
        export_texture_editor_native_dds_task,
    )

    document = getattr(tab, "document", None)
    if document is None:
        return "Open a texture in the Texture Editor first."
    game_path = str(getattr(document.source_binding, "archive_relative_path", "") or "").replace("\\", "/").strip("/")
    if not game_path.casefold().endswith(".dds"):
        return "This texture was not opened from the game's archives, so Live Edit cannot tell which item it belongs to."
    from cdmw.ui.texture_workflow.editor_floating_state import with_composited_floating_selection

    captured, layers = with_composited_floating_selection(
        dataclasses.replace(document),
        copy_texture_editor_layer_pixels(tab.layer_pixels),
        getattr(tab, "_floating_pixels", None),
    )
    output = workspace_temp_folder() / "live-link" / f"{secrets.token_hex(8)}.dds"
    output.parent.mkdir(parents=True, exist_ok=True)
    options = tab._native_dds_options(output)

    def prepare(work: Path, stop_event):
        result = export_texture_editor_native_dds_task(captured, layers, options)
        path = Path(getattr(result, "dds_path", output))
        try:
            data = path.read_bytes()
        finally:
            path.unlink(missing_ok=True)
        return [(game_path, data)]

    # A texture names no model, so only the fence ties it to the item Live Edit had focused.
    fence, _focused_path = _focused_fence()
    return PreviewSpec("import", {}, label=f"texture {PurePosixPath(game_path).name}", source_hash=fence, stage="mod",
                       prepare=prepare)


def new_item_model_spec(tab) -> PreviewSpec | str:
    workflow = getattr(tab, "workflow", tab)
    controller = getattr(workflow, "controller", None)
    path = getattr(controller, "last_model_import_path", None)
    if path is None:
        return "Import a model in Create New Item first."
    path = Path(path)
    if path.suffix.casefold() not in SINGLE_FILE_MODELS:
        return f"Live Link previews a GLB or ZIP model; {path.name} needs files beside it. Export it as GLB first."
    if not path.is_file():
        return f"{path.name} is no longer on disk."

    def prepare(_work: Path, _stop_event):
        return [(path.name, path)]

    fence, _focused_path = _focused_fence()
    return PreviewSpec("import", {}, label=f"model {path.name}", source_hash=fence, stage="model", prepare=prepare)


def new_item_effect_spec(workspace) -> PreviewSpec | str:
    """Create New Item's staged visual effect, applied on the focused item through ``effect_apply``."""

    from cdmw.domain.new_item.effect_stage import live_edit_layer_args

    state = getattr(workspace, "staged_state", None)
    state = state() if callable(state) else state
    args = live_edit_layer_args(getattr(state, "stem", "") if state is not None else "")
    if args is None:
        return "Choose an effect in Visual Effects first; Live Edit applies the shipped effect it names."
    return PreviewSpec("effect_apply", args, label=f"effect {args['stem']}")


def draw_spec(_tab=None) -> PreviewSpec:
    return PreviewSpec("draw", {"weapon": "current"}, label="Draw")


def stow_spec(_tab=None) -> PreviewSpec:
    return PreviewSpec("stow", {"weapon": "current"}, label="Stow")


__all__ = ["BIND_POSE_NOTE", "draw_spec", "mesh_geometry_spec", "show_bind_pose_before_staging", "mesh_original_spec", "mesh_painted_material_spec", "new_item_effect_spec", "new_item_model_spec",
           "speed_spec", "stow_spec", "texture_spec"]
