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
    captured = dataclasses.replace(document)
    layers = copy_texture_editor_layer_pixels(tab.layer_pixels)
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


def draw_spec(_tab=None) -> PreviewSpec:
    return PreviewSpec("draw", {"weapon": "current"}, label="Draw")


def stow_spec(_tab=None) -> PreviewSpec:
    return PreviewSpec("stow", {"weapon": "current"}, label="Stow")


__all__ = ["draw_spec", "mesh_painted_material_spec", "new_item_model_spec", "stow_spec", "texture_spec"]
