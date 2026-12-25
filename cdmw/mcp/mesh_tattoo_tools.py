"""The Mesh Editor's Tattoos tool by numbers: open a body, place designs, build the mod.

* ``mesh.tattoo_open`` opens a playable character's body or face with the tool on, as the
  Tattoos button at the top of the Mesh Editor does;
* ``mesh.tattoo`` uses the panel by name (``editor_control`` "tattoo"): file paths and
  places are given as values instead of choosers and clicks, and the helper answers with
  the panel's state and its reason when it refuses;
* ``mesh.tattoo_targets`` lists the game's tattoos a mod may replace;
* ``mesh.tattoo_export`` writes that mod from the tattoos placed now.

Experimental, like the tool itself: no tattoo mod has been tested in game yet.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from cdmw.mcp.errors import FAILED, INVALID_ARGUMENTS, NOT_FOUND, UNAVAILABLE, ToolError
from cdmw.mcp.names import EDIT, OUTPUT, READ
from cdmw.mcp.tools import ON_WORKER, Tool, object_schema

OPEN_S = 180.0
#: Baking a full sheet takes a second or two; a slow computer gets longer before "no answer".
BAKE_S = 60.0
#: The places on a body and on a face that have a name (cdmw_tattoo/spots.rs), in its order.
BODY_SPOTS = (
    "throat", "nape", "middle_chest", "stomach", "upper_back", "lower_back", "left_neck", "right_neck",
    "left_collarbone", "right_collarbone", "left_chest", "right_chest", "left_shoulder", "right_shoulder",
    "left_shoulder_blade", "right_shoulder_blade", "left_ribs", "right_ribs", "left_hip", "right_hip",
    "left_upper_arm", "right_upper_arm", "left_inner_upper_arm", "right_inner_upper_arm", "left_elbow",
    "right_elbow", "left_forearm", "right_forearm", "left_inner_forearm", "right_inner_forearm", "left_wrist",
    "right_wrist", "left_back_of_hand", "right_back_of_hand", "left_palm", "right_palm", "left_thigh",
    "right_thigh", "left_outer_thigh", "right_outer_thigh", "left_back_of_thigh", "right_back_of_thigh",
    "left_knee", "right_knee", "left_shin", "right_shin", "left_calf", "right_calf", "left_ankle", "right_ankle",
    "left_foot", "right_foot")
FACE_SPOTS = (
    "forehead", "between_brows", "nose", "chin", "left_eyebrow", "right_eyebrow", "left_temple", "right_temple",
    "left_under_eye", "right_under_eye", "left_cheekbone", "right_cheekbone", "left_cheek", "right_cheek",
    "left_jaw", "right_jaw")
ALL_SPOTS = (*BODY_SPOTS, *FACE_SPOTS)
NUMBERS_2 = {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "number"}}
NUMBERS_3 = {"type": "array", "minItems": 3, "maxItems": 3, "items": {"type": "number"}}
_SOMEWHERE = ("spot", "point", "view")
_PLACE = (*_SOMEWHERE, "move_cm", "width_cm", "turn_degrees", "strength", "reach", "flip", "stay_on_part", "wrap",
          "fit_around", "mirror", "visible")
#: The arguments each action takes besides 'action'; any other is refused.
ACTION_ARGUMENTS: dict[str, tuple[str, ...]] = {
    "state": (), "start": (), "end": (),
    "add_design": ("path", "name", "white_is_clear"),
    "update_design": ("design_id", "name", "path", "white_is_clear"), "remove_design": ("design_id",),
    "place": ("design_id", *_PLACE), "update": ("tattoo_id", "design_id", "layer", *_PLACE),
    "duplicate": ("tattoo_id", *_PLACE), "remove": ("tattoo_id",), "remove_all": (),
    "undo": (), "redo": (), "show_arms": ("visible",), "base_sheet": ("path",), "keep_colours": ("keep_colours",),
    "open_project": ("path",), "save_project": ("output_path",), "save_sheet": ("output_path",),
}
REQUIRED: dict[str, tuple[str, ...]] = {
    "add_design": ("path",), "update_design": ("design_id",), "remove_design": ("design_id",),
    "place": ("design_id",), "update": ("tattoo_id",), "duplicate": ("tattoo_id",), "remove": ("tattoo_id",),
    "show_arms": ("visible",), "base_sheet": ("path",), "keep_colours": ("keep_colours",),
    "open_project": ("path",), "save_project": ("output_path",), "save_sheet": ("output_path",),
}
#: Actions that read the picture or project file in 'path'.
_READS_FILE = {"add_design": (".png", ".dds"), "update_design": (".png", ".dds"), "base_sheet": (".png", ".dds"),
               "open_project": (".cdmwtattoo",)}
_SAVES = {"save_project": ".cdmwtattoo", "save_sheet": ".png"}
_FILE = {"type": "string", "minLength": 3, "maxLength": 1024}


def _control(call, arguments: dict[str, object], answer_s: float = BAKE_S) -> dict[str, object]:
    from cdmw.mcp.editor_control import editor_control

    return editor_control(call, "tattoo", arguments, answer_s=answer_s)


def _tattoo(call) -> dict[str, object]:
    from cdmw.mcp.editor_control import control_outcome

    a = call.arguments
    action = str(a.get("action") or "")
    if action not in ACTION_ARGUMENTS:
        raise ToolError(INVALID_ARGUMENTS, f"Unknown Tattoos action {action!r}.")
    extra = sorted(set(a) - {"action", *ACTION_ARGUMENTS[action]})
    if extra:
        raise ToolError(INVALID_ARGUMENTS, f"Action {action} takes "
                                           f"{', '.join(ACTION_ARGUMENTS[action]) or 'nothing more'}; not {extra[0]}.")
    missing = [key for key in REQUIRED.get(action, ()) if key not in a]
    if missing:
        raise ToolError(INVALID_ARGUMENTS, f"Action {action} needs {', '.join(missing)}.")
    places = [key for key in _SOMEWHERE if key in a]
    if len(places) > 1 or (action == "place" and not places):
        raise ToolError(INVALID_ARGUMENTS, f"Give {action} one of 'spot', 'point' or 'view'.")
    arguments = {key: a[key] for key in ("action", *ACTION_ARGUMENTS[action]) if key in a}
    if action in _READS_FILE and arguments.get("path") is not None:
        path = Path(str(arguments["path"]))
        if not path.is_absolute() or path.suffix.lower() not in _READS_FILE[action] or not path.is_file():
            raise ToolError(INVALID_ARGUMENTS, "path must be the full path of an existing "
                                               f"{' or '.join(_READS_FILE[action])} file.")
    elif action in ("add_design", "open_project"):
        raise ToolError(INVALID_ARGUMENTS, f"Action {action} needs path.")
    if action in _SAVES:
        path = Path(str(arguments.pop("output_path")))
        if not path.is_absolute() or path.suffix.lower() != _SAVES[action]:
            raise ToolError(INVALID_ARGUMENTS, f"output_path must be a full path ending in {_SAVES[action]}.")
        arguments["path"] = str(path)
    outcome = control_outcome(_control(call, arguments), "tattoos")
    made = {"place": ("tattoo_id", "selected_tattoo"), "duplicate": ("tattoo_id", "selected_tattoo"),
            "add_design": ("design_id", "chosen_design")}.get(action)
    if made is not None and outcome["done"]:
        # What to name in the next call; designs and tattoos count their ids together.
        return {"done": True, made[0]: (outcome["tattoos"] or {}).get(made[1]), "tattoos": outcome["tattoos"]}
    return outcome


def _effect(call) -> str:
    action = str(call.arguments.get("action") or "")
    return READ if action == "state" else OUTPUT if action in _SAVES else EDIT


# ----- open a body or face --------------------------------------------------------------------
def _open(call) -> dict[str, object]:
    from cdmw.mcp.mesh_tools import _act, _view, shown_document
    from cdmw.ui.mesh_editor.tattoo_flow import open_tattoo_model, tattoo_model

    context = call.context
    try:
        model = tattoo_model(str(call.arguments["character"]), str(call.arguments.get("part") or "body"))
    except ValueError as error:
        raise ToolError(INVALID_ARGUMENTS, str(error)) from None
    done = threading.Event()
    box: dict[str, str] = {}
    deadline = time.monotonic() + OPEN_S

    def show_editor() -> bool:
        """The Mesh Editor is built when its page is first shown."""

        if _view(context) is None:
            shell = getattr(getattr(context, "window", None), "shell", None)
            page = getattr(shell, "mesh_editor_tab", None)
            if page is None:
                return True
            shell._activate_tool_widget(page)
        return _view(context) is not None

    while not context.ui_call(show_editor):
        call.check_cancelled()
        if time.monotonic() > deadline:
            raise ToolError(UNAVAILABLE, "The Mesh Editor did not open.")
        time.sleep(0.1)

    def start() -> dict[str, object]:
        from cdmw.mcp.mesh_hair_tools import _setup_document

        def finished(error: str) -> None:
            box["error"] = error
            done.set()

        open_tattoo_model(_setup_document(context), model, finished)
        return {"opened": True}

    _act(call, start)
    while not done.wait(0.05):
        call.check_cancelled()
        if time.monotonic() > deadline:
            raise ToolError(FAILED, f"CDMW did not find {model.label} in time.")
    if box["error"]:
        raise ToolError(UNAVAILABLE, box["error"])

    def ready() -> bool:
        tab = shown_document(context)
        return bool(getattr(tab, "standalone_rust_ready", False)) and not getattr(tab, "_pending_tattoo_start", None)

    while not context.ui_call(ready):
        call.check_cancelled()
        if time.monotonic() > deadline:
            return {"opened": True, "ready": False, "path": model.path,
                    "message": "The body is still opening; mesh_state says when the editor is ready."}
        time.sleep(0.1)
    return {"opened": True, "ready": True, "path": model.path, "character": model.character, "part": model.part}


# ----- the game's tattoos and the mod ------------------------------------------------------------
def _shown_mesh_path(call) -> str:
    from cdmw.mcp.mesh_tools import ready_document
    from cdmw.ui.mesh_editor.tattoo_flow import _mesh_path

    path = call.context.ui_call(
        lambda: _mesh_path(getattr(ready_document(call.context), "standalone_rust_authoring_session", None)))
    if not path:
        raise ToolError(UNAVAILABLE, "Open a character's body or face first (mesh_tattoo_open).")
    return path


def _entry(call, path: str):
    index = call.context.resident_index(call.cancel_event)
    rows = tuple(index.by_path.get(path.replace("\\", "/").strip("/").casefold(), ()) or ())
    return rows[0] if rows else None


def _targets_for(call, kind: str, mesh_path: str):
    from cdmw.services.archive_read_service import read_archive_entry_data
    from cdmw.services.mesh_tattoo_export import PALETTE_PATH, TattooExportError, tattoo_targets, who_wears

    entry = _entry(call, PALETTE_PATH)
    if entry is None:
        raise ToolError(NOT_FOUND, "The game's tattoo list is not in the loaded archives.")
    wearer = who_wears(mesh_path)
    try:
        return wearer, tattoo_targets(read_archive_entry_data(entry)[0], kind, wearer)
    except TattooExportError as error:
        raise ToolError(FAILED, str(error)) from None


def _tattoo_kind(call) -> str:
    answer = _control(call, {"action": "state"})
    state = answer.get("state") or {}
    kind = str(state.get("kind") or "")
    if kind not in ("body", "face"):
        raise ToolError(UNAVAILABLE, "Open a character's body or face first (mesh_tattoo_open).")
    return kind


def _targets(call) -> dict[str, object]:
    wearer, targets = _targets_for(call, kind := _tattoo_kind(call), _shown_mesh_path(call))
    return {"kind": kind, "worn_by": wearer,
            "tattoos": [{"path": target.path, "label": target.label, "icon_path": target.icon_path,
                         "shared_by_men_and_women": target.shared,
                         "in_archives": _entry(call, target.path) is not None} for target in targets]}


def _export(call) -> dict[str, object]:
    from cdmw.domain.packages.export_policy import ModPackageExportOptions
    from cdmw.mcp.mesh_tools import ready_document
    from cdmw.models import ModPackageInfo
    from cdmw.services.mesh_tattoo_export import (
        TattooExportError, build_tattoo_mod, default_package_info, sheet_file)

    a = call.arguments
    folder = Path(str(a["folder"]))
    if not folder.is_dir():
        raise ToolError(INVALID_ARGUMENTS, f"The output folder does not exist: {folder}")
    kind = _tattoo_kind(call)
    _wearer, targets = _targets_for(call, kind, _shown_mesh_path(call))
    wanted = str(a["target"]).replace("\\", "/").strip().strip("/").casefold()
    target = next((item for item in targets if wanted in (item.path, item.label.casefold())), None)
    if target is None:
        raise ToolError(NOT_FOUND, f"{a['target']} is not one of the game's tattoos this body can replace; "
                                   "mesh_tattoo_targets lists them.")
    entry = _entry(call, target.path)
    if entry is None:
        raise ToolError(NOT_FOUND, f"{target.path} is not in the loaded archives.")
    answer = _control(call, {"action": "sheet"})
    sheet = (answer.get("state") or {}).get("sheet")
    if not answer.get("ok") or not isinstance(sheet, dict):
        raise ToolError(FAILED, str(answer.get("message") or "The Mesh Editor made no tattoo sheet."))
    root = call.context.ui_call(
        lambda: Path(ready_document(call.context).standalone_rust_authoring_session.root))
    icon = None
    if a.get("replace_icon", True) and sheet.get("icon") and target.icon_path:
        icon_entry = _entry(call, target.icon_path)
        icon = (icon_entry, sheet_file(root, sheet["icon"])) if icon_entry is not None else None
    no_encrypt = bool(a.get("create_no_encrypt_file", True))
    info = default_package_info(ModPackageInfo(
        title=str(a.get("title") or ""), version=str(a.get("version") or "1.0").strip() or "1.0",
        author=str(a.get("author") or "").strip(), description=str(a.get("description") or "")), target)
    try:
        result = build_tattoo_mod(
            entry, sheet_file(root, sheet.get("file")), icon=icon, parent_root=folder, package_info=info,
            export_options=ModPackageExportOptions(create_no_encrypt_file=no_encrypt,
                                                   create_zip=bool(a.get("create_zip", False))),
            create_no_encrypt_file=no_encrypt, stop_event=call.cancel_event)
    except TattooExportError as error:
        raise ToolError(FAILED, str(error)) from None
    return {"target": target.path, "label": target.label, "tattoos": sheet.get("count"),
            "replaced_icon": icon is not None, "package_root": str(result.package_root),
            "written_files": [str(path) for path in result.written_files],
            "message": "Not tested in game. Everyone who wears this tattoo gets the new design."}


def mesh_tattoo_tools() -> list[Tool]:
    flag = {"type": "boolean"}
    whole = {"type": "integer", "minimum": 1}
    return [
        Tool(name="mesh.tattoo", family="mesh", title="Tattoos",
             description=(
                 "The Tattoos tool (experimental) for the character's body or face open in the shown document "
                 "(mesh_tattoo_open opens one). It lays pictures on the skin in 3D across the shoulder, neck and wrist"
                 " seams. mesh_tattoo_draw makes a design from nothing, mesh_tattoo_import takes one from almost any "
                 "picture, and mesh_tattoo_view shows the result close up. 'action' picks what this tool does, each "
                 "with its own arguments: state (the designs and the placed tattoos with their ids, places and "
                 "settings, bottom one first, and what the user has selected); start and end (the tool on, or the "
                 "plain skin again; what was placed is kept); add_design {path, name, white_is_clear} (a .png or .dds "
                 "picture as it is; white_is_clear for a drawing on white paper); update_design {design_id, name, "
                 "path, white_is_clear} (what is placed with it changes too); remove_design {design_id}; place "
                 "{design_id, a place, width_cm, turn_degrees (counter-clockwise as you look at the skin), strength 0 "
                 "to 1, reach (how far the skin may curve away and still take ink; 1 to begin with), flip, "
                 "stay_on_part (on to begin with: no ink on other parts close by, such as the hip behind an arm), wrap "
                 "(around an arm or leg like a sleeve), fit_around (just wide enough to go around once, with wrap), "
                 "mirror (also on the other side, where writing reads backwards; duplicate keeps it readable), "
                 "visible}; update {tattoo_id, the same settings, design_id to swap its picture, layer front, forward,"
                 " backward or back}; duplicate {tattoo_id, a place and the same settings}; remove {tattoo_id}; "
                 "remove_all; undo; redo; show_arms {visible} (false takes both arms out of the 3D view, to see and "
                 "reach the ribs and hips behind them; only the view changes); base_sheet {path or null} (a finished "
                 "tattoo texture under the placed ones);"
                 " keep_colours {keep_colours} (untested in game; off, the barbershop colours the ink); open_project "
                 "{path}; save_project {output_path .cdmwtattoo}; save_sheet {output_path .png}. A place is one of "
                 "'spot' (a name; left and right are the character's own), 'point' [x, y, z] in the mesh's metres (y "
                 "up, the character faces -z, its left is +x) or 'view' [across, down] from 0 to 1 in the 3D view; "
                 "'move_cm' [right, up] slides it from there over the skin as you look at it, or from where the tattoo"
                 " is now. 'message' carries the panel's reason when it refuses."),
             input_schema=object_schema({
                 "action": {"type": "string", "enum": list(ACTION_ARGUMENTS)},
                 "path": {**_FILE, "type": ["string", "null"]}, "output_path": _FILE,
                 "name": {"type": "string", "minLength": 1, "maxLength": 120},
                 "white_is_clear": flag, "design_id": whole, "tattoo_id": whole,
                 "layer": {"type": "string", "enum": ["front", "forward", "backward", "back"]},
                 "spot": {"type": "string", "enum": list(ALL_SPOTS)}, "point": NUMBERS_3, "move_cm": NUMBERS_2,
                 "view": {"type": "array", "minItems": 2, "maxItems": 2,
                          "items": {"type": "number", "minimum": 0, "maximum": 1}},
                 "width_cm": {"type": "number", "minimum": 0.5, "maximum": 150},
                 "turn_degrees": {"type": "number", "minimum": -360, "maximum": 360},
                 "strength": {"type": "number", "minimum": 0, "maximum": 1},
                 "reach": {"type": "number", "minimum": 0.05, "maximum": 3},
                 "flip": flag, "stay_on_part": flag, "wrap": flag, "fit_around": flag, "mirror": flag, "visible": flag,
                 "keep_colours": flag}, ["action"]),
             effect=EDIT, effect_of=_effect, output_paths=("output_path",), route="helper:editor_control tattoo",
             handler=_tattoo, runs_on=ON_WORKER, keywords=("tattoo", "skin", "decal", "ink")),
        Tool(name="mesh.tattoo_open", family="mesh", title="Open a Body for Tattoos",
             description="Open Kliff's, Damiane's or Oongka's 'part' (body or face) in the Mesh Editor with the "
                         "Tattoos tool (experimental) on, as the Tattoos button at the top of the Mesh Editor does. "
                         "Tattoos kept from the last time come back. An unfinished edit in the shown document is "
                         "kept; the body then opens in a new document.",
             input_schema=object_schema({
                 "character": {"type": "string", "enum": ["Kliff", "Damiane", "Oongka"]},
                 "part": {"type": "string", "enum": ["body", "face"], "default": "body"}}, ["character"]),
             effect=EDIT, route="ui:tattoo_flow.open_tattoo_model", handler=_open, runs_on=ON_WORKER),
        Tool(name="mesh.tattoo_targets", family="mesh", title="Game Tattoos a Mod Can Replace",
             description="The barbershop's tattoos for the body or face open in the Tattoos tool (experimental), in "
                         "the game's order: each one's texture path, label, barbershop picture and whether men and "
                         "women share it. mesh_tattoo_export replaces one of them.",
             input_schema=object_schema({}), effect=READ, route="service:mesh_tattoo_export.tattoo_targets",
             handler=_targets, runs_on=ON_WORKER),
        Tool(name="mesh.tattoo_export", family="mesh", title="Build Tattoo Mod",
             description="Write a mod in 'folder' (experimental, not tested in game) in which the tattoos placed now "
                         "replace the game's 'target' (a path or label from mesh_tattoo_targets), encoded with that "
                         "texture's size and format. Everyone who wears that tattoo gets the new design; its colour, "
                         "strength and place are set at the barber in game. 'replace_icon' also changes its "
                         "barbershop picture; 'create_zip' also writes a .zip. The game's files are not changed.",
             input_schema=object_schema({
                 "target": {"type": "string", "minLength": 3, "maxLength": 512},
                 "folder": _FILE, "title": {"type": "string", "maxLength": 200},
                 "author": {"type": "string", "maxLength": 200}, "version": {"type": "string", "maxLength": 40},
                 "description": {"type": "string", "maxLength": 2000},
                 "replace_icon": {"type": "boolean", "default": True},
                 "create_zip": {"type": "boolean", "default": False},
                 "create_no_encrypt_file": {"type": "boolean", "default": True}}, ["target", "folder"]),
             effect=OUTPUT, output_folders=("folder",), route="service:mesh_tattoo_export.build_tattoo_mod",
             handler=_export, runs_on=ON_WORKER),
    ]


__all__ = ["ACTION_ARGUMENTS", "ALL_SPOTS", "BODY_SPOTS", "FACE_SPOTS", "mesh_tattoo_tools"]
