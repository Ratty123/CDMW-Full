"""UI & HUD Studio: read the recipe, canvas and layouts; record edits; export the HUD mod.

Five typed tools over the open `ui_hud_studio` tab:

- ``ui_hud.state`` (read): readiness, the recipe's edits, Undo/Redo, and the HUD Canvas
  boxes for a viewport (computed, the canvas itself is not changed);
- ``ui_hud.layout`` (read): the shipped layouts, or one layout's element rows;
- ``ui_hud.edit`` (edit): Quick-Tweak a component, set or remove a stylesheet property,
  record a layout edit, start from a preset, clear, undo, redo, or set the canvas view.
  Every change is one studio Undo step and only changes the recipe, never a file;
- ``ui_hud.export`` (output): write the recipe as a DMM loose mod into a folder;
- ``ui_hud.save_recipe`` (output): save the recipe JSON to a new file.

Writes and outputs ask through the app's approval policy (their effect class). The
game archives and DMM's folder are only read; outputs go to the folder or file named.
"""

from __future__ import annotations

import time

from cdmw.mcp.errors import FAILED, INVALID_ARGUMENTS, NOT_FOUND, UNAVAILABLE, ToolError
from cdmw.mcp.names import EDIT, OUTPUT, READ
from cdmw.mcp.rail_actions import BOOL, PATH, ROW, TEXT, choices, output, page, required, tool
from cdmw.mcp.tools import ON_WORKER

KEY = "ui_hud_studio"
EXPORT_WAIT_S = 120.0
COUNT = {"type": "integer", "minimum": 1, "maximum": 500}


def _studio(call):
    studio = page(call, KEY)
    if studio.index is None:
        raise ToolError(UNAVAILABLE, studio.status.text() or "The studio is still reading the game's UI files.")
    return studio


def _box(box) -> dict:
    return {"id": box.id, "label": box.label, "rect": list(box.rect.rounded()), "visible": box.visible,
            "opacity": box.opacity, "scale": list(box.scale), "sprite": box.sprite, "notes": list(box.notes)}


def _canvas(studio, viewport_id=None, frame_id=None) -> dict:
    from cdmw.domain.ui_hud.layout_engine import hud_boxes, viewport_by_id
    from cdmw.domain.ui_hud.quick_tweaks import SAFE_ZONE_FILE

    canvas = studio.extra_pages.get("canvas")
    if canvas is None:
        return {}
    viewport = viewport_by_id(viewport_id or str(canvas.viewport.currentData() or "16:9"))
    frame = frame_id or str(canvas.frame.currentData() or "max-size")
    layout = hud_boxes(viewport, canvas.targets(), canvas._properties, studio.recipe.css, frame_id=frame,
                       safe_zone_file=SAFE_ZONE_FILE, sprites=canvas.sprite_names)
    return {"badge": canvas.badge.text(), "viewport": viewport.id, "frame": frame,
            "mode": str(canvas.mode.currentData() or ""), "selected": canvas.view.selected_id,
            "screen": list(layout.frame.screen.rounded()), "safe_zone": list(layout.frame.rect.rounded()),
            "boxes": [_box(box) for box in layout.boxes], "missing": list(layout.missing)}


def _state(studio, args=None) -> dict:
    args = args or {}
    recipe = studio.recipe
    start = int(args.get("offset", 0))
    edits = [{"kind": "css", "file": e.file, "target": e.selector, "change": e.property,
              "value": None if e.removes else e.value} for e in recipe.css]
    edits += [{"kind": "layout", "file": e.file, "target": "/".join(str(step) for step in e.path),
               "change": e.op + (f":{e.key}" if e.key else ""), "value": e.describe_value()} for e in recipe.dom]
    edits += [{"kind": r.kind, "file": r.target, "target": r.target, "change": "replace", "value": r.source}
              for r in recipe.replacements]
    end = start + int(args.get("count", 100))
    state = {"ready": studio.index is not None, "status": studio.status.text(),
             "title": recipe.title, "preset": recipe.preset, "files": list(recipe.files),
             "counts": {"css": len(recipe.css), "layout": len(recipe.dom), "replacements": len(recipe.replacements)},
             "tweaks": {key: dict(value) for key, value in recipe.tweaks.items()},
             "undo": bool(studio._undo), "redo": bool(studio._redo),
             "opened_mod": str(studio.opened_mod or ""), "total_edits": len(edits), "edits": edits[start:end]}
    if studio.index is not None:
        state["canvas"] = _canvas(studio, args.get("viewport"), args.get("frame"))
    return state


def _read(call):
    args = {"count": 100, **call.arguments}
    return call.context.ui_call(lambda: _state(page(call, KEY), args))


# ------------------------------------------------------------------------- layouts


def _parse_path(text: str) -> tuple:
    parts = [part for part in str(text).strip("/").split("/") if part != ""]
    if not parts or parts[0] not in ("root", "component"):
        raise ToolError(INVALID_ARGUMENTS, "A layout path looks like 'root/0/2' or 'component/3/0'.")
    try:
        return (parts[0], *(int(part) for part in parts[1:]))
    except ValueError:
        raise ToolError(INVALID_ARGUMENTS, "A layout path's steps after root/component are numbers.") from None


def _load_layout(call, file: str):
    from cdmw.core.uibinary_codec import UiBinaryError
    from cdmw.services.ui_hud_index import normalize
    from cdmw.services.ui_hud_layout import load_layout

    index = call.context.ui_call(lambda: _studio(call).index)
    path = normalize(file)
    if not index.has(path):
        raise ToolError(NOT_FOUND, f"{path} is not one of the game's layouts; ui_hud_layout without 'file' lists them.")
    try:
        return path, load_layout(index.read(path))
    except UiBinaryError as exc:
        raise ToolError(FAILED, f"CDMW will not read {path}: {exc}") from None


def _layout(call):
    from cdmw.services.ui_hud_layout import layout_rows

    args = {"count": 100, **call.arguments}
    start, count = int(args.get("offset", 0)), int(args["count"])
    if not args.get("file"):
        paths = call.context.ui_call(lambda: list(_studio(call).index.uibinary_paths))
        needle = str(args.get("find") or "").lower()
        paths = [path for path in paths if needle in path]
        return {"total": len(paths), "layouts": paths[start:start + count]}
    path, document = _load_layout(call, args["file"])
    call.check_cancelled()
    rows = layout_rows(document)
    needle = str(args.get("find") or "").lower()
    if needle:
        rows = [row for row in rows if needle in row.label.lower() or any(needle in c.lower() for c in row.classes)]
    return {"file": path, "source": document.source_path, "dialect": document.dialect,
            "components": [component["name"] for component in document.components], "total": len(rows),
            "rows": [{"path": "/".join(str(step) for step in row.path), "depth": row.depth, "label": row.label,
                      "kind": row.kind, "classes": list(row.classes), "attributes": dict(row.attributes),
                      "texts": list(row.texts), "events": list(row.events), "editable": row.editable,
                      "note": row.note} for row in rows[start:start + count]]}


# --------------------------------------------------------------------------- edits


def _tweak(studio, args):
    from cdmw.domain.ui_hud.quick_tweaks import TweakState, managed_keys, target_by_id, tweak_edits

    target = target_by_id(required(args, "target"))
    if target is None:
        raise ToolError(NOT_FOUND, f"No HUD component is called {args['target']!r}.")
    document = studio.document(target.file)
    if document is None:
        raise ToolError(NOT_FOUND, f"{target.file} is not in the game files.")
    current = TweakState.from_data(studio.recipe.tweaks.get(target.id, {}))
    changes = {name: args[name] for name in ("hidden", "opacity", "scale", "dx", "dy", "anchor") if name in args}
    state = TweakState.from_data({**current.to_data(), **changes})
    studio.replace_css(managed_keys(target), tweak_edits(target, state, document), tweak_key=target.id,
                       tweak_data=None if state.is_default else state.to_data())


def _css(studio, args):
    from cdmw.domain.ui_hud.css_delta import CssEdit, check_edit_value
    from cdmw.domain.ui_hud.css_document import (
        CssParseError,
        check_property_name,
        check_property_value,
        check_selector,
    )
    from cdmw.services.ui_hud_index import normalize

    file = normalize(required(args, "file"))
    if not studio.index.has(file) or not file.endswith(".css"):
        raise ToolError(NOT_FOUND, f"{file} is not one of the game's stylesheets.")
    selector, name = required(args, "selector"), required(args, "property")
    value = None if args.get("remove") else required(args, "value")
    try:
        check_selector(selector)
        check_property_name(name)
        edit = CssEdit(file, (selector,), name, value)
        if value is not None:
            check_property_value(value)
            check_edit_value(edit)
    except (ValueError, CssParseError) as exc:
        raise ToolError(INVALID_ARGUMENTS, str(exc)) from None
    studio.add_css([edit])


def _canvas_view(studio, args):
    from cdmw.mcp.rail_actions import choose

    canvas = studio.extra_pages.get("canvas")
    if canvas is None:
        raise ToolError(UNAVAILABLE, "This build has no HUD Canvas.")
    for key, combo in (("viewport", canvas.viewport), ("frame", canvas.frame), ("mode", canvas.mode)):
        if key in args:
            choose(combo, args[key])
    studio.tabs.setCurrentWidget(canvas)


def _edit(call):
    from cdmw.domain.ui_hud.layout_edits import LayoutEditError, node_at, record_edit

    args = call.arguments
    action = args["action"]
    edit = None
    if action == "layout":
        file, document = _load_layout(call, required(args, "file"))
        path = _parse_path(required(args, "path"))
        node = node_at(document.data, path)
        op = required(args, "op")
        value = None if args.get("remove") else args.get("value")
        if op == "classes":
            value = str(value or "").split()
        elif value is None and not (op == "attribute" and args.get("remove")):
            raise ToolError(INVALID_ARGUMENTS, "This layout edit needs 'value'.")
        try:
            edit = record_edit(file, path, node, op, value, str(args.get("key") or ""))
        except LayoutEditError as exc:
            raise ToolError(INVALID_ARGUMENTS, str(exc)) from None

    def change():
        studio = _studio(call)
        if action == "tweak":
            _tweak(studio, args)
        elif action == "css":
            _css(studio, args)
        elif action == "layout":
            studio.add_dom([edit])
        elif action == "undo" and not studio.undo():
            raise ToolError(UNAVAILABLE, "There is nothing to undo.")
        elif action == "redo" and not studio.redo():
            raise ToolError(UNAVAILABLE, "There is nothing to redo.")
        elif action == "preset":
            if not studio.start_from(required(args, "preset"), confirm=False):
                raise ToolError(NOT_FOUND, f"No preset is called {args['preset']!r}.")
        elif action == "clear":
            studio.clear_recipe()
        elif action == "canvas_view":
            _canvas_view(studio, args)
        return _state(studio, {"count": 20})

    return call.context.ui_call(change)


# -------------------------------------------------------------------------- output


def _export(call):
    args = call.arguments
    folder = output(call, args["folder"], folder=True)

    def start():
        studio = _studio(call)
        if studio.recipe.empty:
            raise ToolError(UNAVAILABLE, "The recipe has no edits to export.")
        export = studio.export_page
        export.title.setText(args["title"])
        for key, field in (("author", export.author), ("version", export.version),
                           ("description", export.description)):
            if key in args:
                field.setText(str(args[key]))
        export.folder.setText(str(folder))
        export.zip_copy.setChecked(bool(args.get("zip", False)))
        export.last_result = None
        export.export()
        return export.output.toPlainText()

    first = call.context.ui_call(start)
    if not first.startswith("Building"):
        raise ToolError(FAILED, first)
    deadline = time.monotonic() + EXPORT_WAIT_S

    def poll():
        export = _studio(call).export_page
        return export.last_result, export.output.toPlainText()

    while True:
        call.check_cancelled()
        result, text = call.context.ui_call(poll)
        if result is not None:
            return {"folder": str(result.folder), "replaced": result.replaced, "files": list(result.files),
                    "zip": str(result.zip_path or ""), "warnings": list(result.warnings), "report": text}
        if not text.startswith("Building"):
            raise ToolError(FAILED, text)
        if time.monotonic() > deadline:
            raise ToolError(FAILED, "The export did not finish in time; ui_hud_state shows its progress.")
        time.sleep(0.05)


def _save_recipe(call):
    target = output(call, call.arguments["path"])
    if target.suffix.lower() != ".json":
        raise ToolError(INVALID_ARGUMENTS, "Save the recipe as a .json file.")

    def save():
        studio = _studio(call)
        if not studio.save_recipe_file(target):
            raise ToolError(FAILED, studio.status.text())
        return {"saved": str(target), **_state(studio, {"count": 1})}

    return call.context.ui_call(save)


def ui_hud_tools():
    from cdmw.domain.ui_hud.layout_engine import FRAMES, VIEWPORTS
    from cdmw.domain.ui_hud.quick_tweaks import ANCHORS, PRESETS, TWEAK_TARGETS

    targets = [target.id for target in TWEAK_TARGETS]
    view = {"viewport": choices(*(v.id for v in VIEWPORTS)), "frame": choices(*(f[0] for f in FRAMES))}
    return [
        tool("ui_hud.state", READ, "Read the UI & HUD Studio recipe, Undo/Redo and the approximate HUD Canvas "
             "boxes for a viewport.", "ui:UiHudStudioWorkspace", _read,
             {**view, "offset": ROW, "count": COUNT}),
        tool("ui_hud.layout", READ, "List the game's compiled layouts, or read one layout's element rows "
             "(paths, classes, attributes, texts, events).", "ui:DomTreePage", _layout,
             {"file": TEXT, "find": TEXT, "offset": ROW, "count": COUNT}, runs_on=ON_WORKER),
        tool("ui_hud.edit", EDIT, "Change the HUD recipe: tweak a component, set a stylesheet property, record a "
             "layout edit, start from a preset, clear, undo, redo or set the canvas view. Files are not written.",
             "ui:UiHudStudioWorkspace", _edit,
             {"action": choices("tweak", "css", "layout", "preset", "clear", "undo", "redo", "canvas_view"),
              "target": choices(*targets), "hidden": BOOL, "opacity": {"type": "number", "minimum": 0, "maximum": 1},
              "scale": {"type": "number", "minimum": 0.1, "maximum": 4}, "dx": {"type": "integer"},
              "dy": {"type": "integer"}, "anchor": choices("", *ANCHORS),
              "file": TEXT, "selector": TEXT, "property": TEXT, "value": TEXT, "remove": BOOL,
              "path": TEXT, "op": choices("classes", "attribute", "id", "text"), "key": TEXT,
              "preset": choices(*(preset.id for preset in PRESETS)),
              "mode": choices("combined", *targets), **view}, ("action",)),
        tool("ui_hud.export", OUTPUT, "Export the HUD recipe as a DMM loose mod folder inside 'folder' "
             "(experimental, untested in game).", "ui:ExportPage.export_button", _export,
             {"folder": PATH, "title": PATH, "author": TEXT, "version": TEXT, "description": TEXT, "zip": BOOL},
             ("folder", "title"), output_folders=("folder",), runs_on=ON_WORKER),
        tool("ui_hud.save_recipe", OUTPUT, "Save the HUD recipe as a new JSON recipe file.",
             "ui:UiHudStudioWorkspace", _save_recipe, {"path": PATH}, ("path",), output_paths=("path",)),
    ]
