"""The `atmosphere.` tools (experimental): Prefabs & World > Atmosphere & Weather.

Service tools read the 32 environment presets and the two global XML presets
(looked up by path, never by reading every prefab), compare them, check a set
of edits, write a DMM mod and read one back. `atmosphere.workspace` shows the
tab and reports what it shows; `atmosphere.workspace_edit` works its controls,
so the user sees and reviews the same edits before pressing Export.

Edits use the studio's JSON shape (`atmosphere_edits`)::

    {"files": {"<archive path>": {"values": {"<key>": value},
                                  "presence": {"<key>": true | false},
                                  "textures": {"<texture key>": "<.dds path>"}}}}

Keys are as `atmosphere.preset` lists them. Reads run without asking; the
workspace edit asks as an edit and the export as an output (the user approves
each in the app). Nothing writes into the game folder: the export goes to a
folder the client names, checked before anyone is asked. Experimental and
untested in game; the 2D preview is approximate and proves nothing in game.
"""

from __future__ import annotations

import threading
from pathlib import Path

from cdmw.mcp.errors import INVALID_ARGUMENTS, NOT_FOUND, UNAVAILABLE, ToolError
from cdmw.mcp.names import EDIT, OUTPUT, READ
from cdmw.mcp.tools import ON_WORKER, Tool, object_schema

EXPERIMENTAL = "Experimental: "
TAB = "prefabs_world"
_TEXT = {"type": "string", "maxLength": 1024}
_PATH = {**_TEXT, "minLength": 1}
_EDITS = {"type": "object", "description": "Atmosphere edits: {files: {path: {values, presence, textures}}} "
                                           "with keys as atmosphere_preset lists them."}
_VALUE = {"type": ["number", "boolean", "string", "array"], "items": {"type": "number"}, "maxItems": 4,
          "description": "A number, true/false, [x, y(, z, w)] or a colour as #RRGGBBAA."}

_LIBRARY_LOCK = threading.Lock()
_LIBRARY: dict[str, object] = {}


def _read(entry):
    from cdmw.services.archive_read_service import read_archive_entry_data

    return read_archive_entry_data(entry)[0]


def _library(context, stop_event=None):
    from cdmw.services.atmosphere_service import AtmosphereError, find_atmosphere_entries, load_atmosphere_library

    root = context.game_folder()
    if not root:
        raise ToolError(UNAVAILABLE, "No game folder is set: the user sets it in Settings > Paths.")
    try:
        located = find_atmosphere_entries(root, stop_event=stop_event)
        key = (str(root), tuple(sorted((path, str(getattr(entry, "paz_file", "")), getattr(entry, "offset", 0))
                                       for path, entry in located.items())))
        with _LIBRARY_LOCK:
            kept = _LIBRARY.get("key"), _LIBRARY.get("library")
        if kept[0] == key and kept[1] is not None:
            return kept[1]
        library = load_atmosphere_library(located, _read, root=str(root), stop_event=stop_event)
    except AtmosphereError as exc:
        raise ToolError(UNAVAILABLE, str(exc)) from None
    with _LIBRARY_LOCK:
        _LIBRARY.clear()
        _LIBRARY.update(key=key, library=library)
    return library


def _edits(arguments):
    from cdmw.services.atmosphere_service import AtmosphereEdits, AtmosphereError

    given = dict(arguments.get("edits") or {})
    if given.get("texture_files"):
        raise ToolError(INVALID_ARGUMENTS, "texture_files names local files and is not taken from a tool; "
                                           "swap texture paths with textures instead.")
    try:
        return AtmosphereEdits.from_data({"version": 1, **given})
    except AtmosphereError as exc:
        raise ToolError(INVALID_ARGUMENTS, str(exc)) from None


def _file(library, path):
    item = library.file(str(path))
    if item is None:
        raise ToolError(NOT_FOUND, f"{path} is not one of the presets atmosphere_presets lists.")
    return item


def _service_errors(function):
    def run(call):
        from cdmw.core.environment_prefab import EnvironmentPrefabError
        from cdmw.core.reflect_xml_edit import ReflectXmlError
        from cdmw.services.atmosphere_service import AtmosphereError

        try:
            return function(call)
        except (AtmosphereError, EnvironmentPrefabError, ReflectXmlError) as exc:
            raise ToolError(INVALID_ARGUMENTS, str(exc)) from None
    return run


# --- service tools --------------------------------------------------------------------


@_service_errors
def _presets(call):
    from cdmw.domain.atmosphere import catalog

    library = _library(call.context, call.cancel_event)
    rows = []
    for item in library.files.values():
        row = {"path": item.path, "label": item.label, "kind": item.kind, "package": item.package,
               "dlc_only": item.dlc, "state": item.state}
        if item.prefab is not None:
            row.update(types=list(item.prefab.types), set=len(item.prefab.present),
                       inherited=len(item.prefab.fields) - len(item.prefab.present),
                       textures=len(item.prefab.textures))
        elif item.xml is not None:
            row.update(values=len(item.xml.values))
        rows.append(row)
    return {"presets": rows, "missing": list(library.missing), "linked_textures": sorted(library.textures),
            "weather_particles": list(library.particles),
            "sections": [{"key": key, "title": title} for key, title in catalog.SECTIONS],
            "starters": [{"key": item.key, "title": item.title, "description": item.description}
                         for item in catalog.STARTERS],
            "note": "Experimental and untested in game. The archives are only read."}


@_service_errors
def _preset(call):
    from cdmw.domain.atmosphere import catalog
    from cdmw.services.atmosphere_service import normalized_value

    library = _library(call.context, call.cancel_event)
    item = _file(library, call.arguments["path"])
    wanted = str(call.arguments.get("section") or "")
    inherited = bool(call.arguments.get("include_inherited", True))
    rows = []
    if item.prefab is not None:
        for field in item.prefab.fields:
            section = catalog.section_for(field.owner_type)
            if (wanted and section != wanted) or (not inherited and not field.present):
                continue
            row = field.to_data()
            row["value"] = normalized_value(field.kind, field.value)
            row.update(section=section, group=catalog.group_for(field.owner_type, field.member),
                       label=catalog.field_label(field.member))
            rows.append(row)
        textures = [texture.to_data() for texture in item.prefab.textures]
    else:
        for value in item.xml.values if item.xml is not None else ():
            section = catalog.LIGHTS if value.key.startswith("light:") else catalog.POST
            if wanted and section != wanted:
                continue
            row = value.to_data()
            row["value"] = normalized_value(value.kind, value.value)
            row.update(section=section, present=True, presence_editable=False)
            rows.append(row)
        textures = [row for row in rows if row["kind"] == "path"]
    return {"path": item.path, "label": item.label, "state": item.state, "dlc_only": item.dlc,
            "fields": rows, "textures": textures}


@_service_errors
def _diff(call):
    from cdmw.services.atmosphere_service import diff_presets

    library = _library(call.context, call.cancel_event)
    edits = _edits(call.arguments) if call.arguments.get("edits") else None
    rows = diff_presets(library, call.arguments["left"], call.arguments["right"], edits,
                        only_different=bool(call.arguments.get("only_different", True)))
    return {"rows": [{"key": row.key, "label": row.label, "section": row.section, "left": row.left,
                      "right": row.right, "left_set": row.left_set, "right_set": row.right_set} for row in rows]}


@_service_errors
def _check(call):
    from cdmw.services.atmosphere_service import build_outputs, check_edits

    library = _library(call.context, call.cancel_event)
    edits = _edits(call.arguments)
    problems = check_edits(library, edits)
    changed = []
    if not problems:
        for output in build_outputs(library, edits, call.cancel_event):
            source = library.file(output.path)
            changed.append({"path": output.path, "dlc_only": output.dlc,
                            "bytes_before": len(source.data) if source is not None else None,
                            "bytes_after": len(output.data)})
    return {"problems": list(problems), "changed": changed, "written": False, "edits": edits.count()}


@_service_errors
def _batch(call):
    from cdmw.services.atmosphere_service import batch_apply

    library = _library(call.context, call.cancel_event)
    edits = _edits(call.arguments)
    paths = call.arguments.get("paths") or [item.path for item in library.presets]
    outcomes = batch_apply(library, edits, paths, call.arguments["key"], call.arguments["value"],
                           override=bool(call.arguments.get("override")))
    return {"outcomes": [{"path": item.path, "outcome": item.outcome} for item in outcomes],
            "edits": edits.to_data(), "written": False}


@_service_errors
def _export(call):
    from cdmw.services.atmosphere_service import export_atmosphere_mod

    library = _library(call.context, call.cancel_event)
    args = call.arguments
    log: list[str] = []
    result = export_atmosphere_mod(library, _edits(args), parent=Path(args["folder"]), title=args["title"],
                                   author=str(args.get("author") or ""), version=str(args.get("version") or "1.0"),
                                   description=str(args.get("description") or ""),
                                   make_zip=bool(args.get("zip")), on_log=log.append, stop_event=call.cancel_event)
    return {"folder": str(result.folder), "replaced": result.replaced, "files": list(result.paths),
            "dlc_only": list(result.dlc_paths), "zip": str(result.zip_path) if result.zip_path else "",
            "note": "Enable the mod in DMM and Mount. Experimental: untested in game."}


@_service_errors
def _mod(call):
    from cdmw.services.atmosphere_service import read_atmosphere_mod

    edits, manifest = read_atmosphere_mod(call.arguments["folder"])
    return {"title": manifest.get("title", ""), "author": manifest.get("author", ""),
            "version": manifest.get("version", ""), "dlc_only": manifest.get("dlc_only", []),
            "edits": edits.to_data()}


# --- the tab ----------------------------------------------------------------------------


def _page_state(page) -> dict:
    library = page.library
    current = page.current_file
    return {"loading": page.loading, "ready": library is not None, "status": page.status.text(),
            "current": current.path if current is not None else "",
            "checked": list(page.checked_paths()), "edits": page.edits.to_data(), "edit_count": page.edits.count(),
            "draft_offered": page.draft_banner.isVisibleTo(page),
            "batch_results": [page.batch_results.item(index).text() for index in range(page.batch_results.count())],
            "presets": len(library.presets) if library is not None else 0}


def _workspace(call):
    from cdmw.mcp.rail_actions import page, ui

    arguments = call.arguments

    def operation():
        workspace = page(call, TAB)
        if arguments.get("open", True):
            call.context.window.shell._activate_tool_key(TAB)
        workspace.show_page("atmosphere")
        atmosphere = workspace.atmosphere
        if arguments.get("path"):
            if atmosphere.library is None:
                raise ToolError(UNAVAILABLE, "The presets are still being read; try again shortly.")
            if not atmosphere.select_file(str(arguments["path"])):
                raise ToolError(NOT_FOUND, f"The tab lists no preset {arguments['path']}.")
        return _page_state(atmosphere)

    return ui(call, operation)


def _workspace_edit(call):
    from cdmw.domain.atmosphere import catalog
    from cdmw.mcp.rail_actions import page, required, ui
    from cdmw.services.atmosphere_service import AtmosphereEdits

    arguments = call.arguments
    action = arguments["action"]

    def operation():
        workspace = page(call, TAB)
        call.context.window.shell._activate_tool_key(TAB)
        workspace.show_page("atmosphere")
        atmosphere = workspace.atmosphere
        if atmosphere.library is None:
            raise ToolError(UNAVAILABLE, "The presets are still being read; try again shortly.")
        path = str(arguments.get("path") or atmosphere.current_path)
        if action in ("set_value", "override", "reset", "swap_texture") and not atmosphere.library.file(path):
            raise ToolError(NOT_FOUND, f"The tab lists no preset {path}.")
        if action == "set_value":
            from cdmw.services.atmosphere_service import field_kind, value_text

            key = str(required(arguments, "key"))
            kind = field_kind(atmosphere.library.file(path), key)
            if not kind:
                raise ToolError(NOT_FOUND, f"{key} is not a value of {path}; atmosphere_preset lists them.")
            if not atmosphere.set_value_text(path, key, kind, value_text(kind, required(arguments, "value"))):
                raise ToolError(INVALID_ARGUMENTS, atmosphere.status.text())
        elif action == "override":
            if not atmosphere.set_override(path, str(required(arguments, "key")), bool(arguments.get("present", True))):
                raise ToolError(INVALID_ARGUMENTS, atmosphere.status.text())
        elif action == "reset":
            atmosphere.reset_value(path, str(required(arguments, "key")))
        elif action == "batch":
            paths = arguments.get("paths") or atmosphere.checked_paths()
            atmosphere.set_checked(paths)
            atmosphere.batch_override_box.setChecked(bool(arguments.get("override")))
            atmosphere.apply_batch(str(required(arguments, "key")), required(arguments, "value"), tuple(paths),
                                   override=bool(arguments.get("override")))
        elif action == "starter":
            wanted = str(required(arguments, "starter"))
            starter = next((item for item in catalog.STARTERS if item.key == wanted), None)
            if starter is None:
                raise ToolError(INVALID_ARGUMENTS, f"No starter {wanted}; atmosphere_presets lists them.")
            if arguments.get("paths"):
                atmosphere.set_checked(arguments["paths"])
            atmosphere.batch_override_box.setChecked(bool(arguments.get("override")))
            atmosphere.apply_starter(starter)
        elif action == "copy_from":
            atmosphere.select_file(path)
            atmosphere.copy_from(str(required(arguments, "source")))
        elif action == "swap_texture":
            if not atmosphere.swap_texture(path, str(required(arguments, "key")), str(arguments.get("new_path") or "")):
                raise ToolError(INVALID_ARGUMENTS, atmosphere.status.text())
        elif action == "load_edits":
            atmosphere.set_edits(_edits(arguments), "Edits loaded by an AI connection; review them before exporting.")
        elif action == "discard_all":
            atmosphere.set_edits(AtmosphereEdits(), "All edits discarded.")
        return _page_state(atmosphere)

    return ui(call, operation)


def _tool(name, effect, description, handler, properties=None, required=(), **options):
    options.setdefault("runs_on", ON_WORKER)
    return Tool(name=name, family="atmosphere", title=name, description=EXPERIMENTAL + description,
                input_schema=object_schema(properties, required), effect=effect,
                route=f"service:cdmw.services.{options.pop('service')}", handler=handler,
                keywords=("atmosphere", "weather", "experimental"), **options)


def atmosphere_tools() -> list[Tool]:
    from cdmw.mcp.rail_actions import tool

    sections = ["", "weather", "sky", "ocean", "post", "lights"]
    return [
        tool("atmosphere.workspace", READ, EXPERIMENTAL + "The Prefabs & World tab (Authoring) on Atmosphere & "
             "Weather: show it, optionally on a preset (path), and return what it shows: whether the presets are "
             "read, the open preset, the checked presets, the edits and the last Batch Apply results. "
             "atmosphere_workspace_edit works its controls; the user reviews and presses Export Mod, or "
             "atmosphere_export writes the mod.",
             "ui:AtmospherePage", _workspace, {"open": {"type": "boolean", "default": True}, "path": _TEXT},
             keywords=("atmosphere", "weather", "experimental", "prefabs & world")),
        tool("atmosphere.workspace_edit", EDIT, EXPERIMENTAL + "Work the Atmosphere & Weather page's controls so the "
             "user sees the same edits: set_value (path, key, value), override (path, key, present: true adds "
             "an inherited value or switches on one whose check flag is stored off, false removes it), reset (path, key), batch (key, value, paths, override), "
             "starter (starter, paths, override), copy_from (source into path), swap_texture (path, key, "
             "new_path; empty resets), load_edits (edits) or discard_all. Nothing is written: the user reviews "
             "and presses Export Mod.",
             "ui:AtmospherePage.edits", _workspace_edit,
             {"action": {"type": "string", "enum": ["set_value", "override", "reset", "batch", "starter",
                                                    "copy_from", "swap_texture", "load_edits", "discard_all"]},
              "path": _TEXT, "key": _TEXT, "value": _VALUE, "present": {"type": "boolean"},
              "paths": {"type": "array", "maxItems": 64, "items": _PATH},
              "override": {"type": "boolean", "default": False},
              "starter": {"type": "string", "enum": ["clean_lens", "clear_skies", "calm_sea"]},
              "source": _TEXT, "new_path": _TEXT, "edits": _EDITS},
             ("action",), keywords=("atmosphere", "weather", "experimental", "prefabs & world")),
        _tool("atmosphere.presets", READ, "The environment presets (32 prefabs) and the global XML presets "
              "(default.xml, lightpreset.xml) with what each sets, which only the DLC ships, why one cannot be "
              "written, the linked sky and climate textures, the weather particle effects, the five sections "
              "and the Start from choices. Needs the game folder set; reads only these files.", _presets,
              service="atmosphere_service.load_atmosphere_library", paged="presets"),
        _tool("atmosphere.preset", READ, "One preset's values by key: section, group, label, kind, value (colours as "
              "#RRGGBBAA), whether the preset sets it or inherits it, whether Override can add or remove it, and "
              "its texture paths.", _preset,
              {"path": _PATH, "section": {"type": "string", "enum": sections},
               "include_inherited": {"type": "boolean", "default": True}}, ("path",),
              service="atmosphere_service.load_atmosphere_library", paged="fields"),
        _tool("atmosphere.diff", READ, "Two presets side by side (with edits when given): each value that differs, "
              "or every value with only_different false.", _diff,
              {"left": _PATH, "right": _PATH, "edits": _EDITS, "only_different": {"type": "boolean", "default": True}},
              ("left", "right"), service="atmosphere_service.diff_presets", paged="rows"),
        _tool("atmosphere.check", READ, "Build every file the edits change, in memory, and report the problems "
              "(one line each) or each changed file's size before and after. Writes nothing.", _check,
              {"edits": _EDITS}, ("edits",), service="atmosphere_service.check_edits"),
        _tool("atmosphere.batch", READ, "Set one key to one value in many presets (all by default) and return, per "
              "preset, set, added (with override), inherited or why not, plus the resulting edits. Writes nothing; "
              "pass the edits to atmosphere_export or atmosphere_workspace_edit load_edits.", _batch,
              {"key": _PATH, "value": _VALUE, "paths": {"type": "array", "maxItems": 64, "items": _PATH},
               "override": {"type": "boolean", "default": False}, "edits": _EDITS}, ("key", "value"),
              service="atmosphere_service.batch_apply"),
        _tool("atmosphere.export", OUTPUT, "Write the edits as the DMM mod 'title' in 'folder' (DMM's mods folder "
              "or another folder), with the edits kept in manifest.json so the studio reopens it, and an optional "
              "ZIP copy. A mod of that name CDMW wrote is replaced; any other folder is refused. The game files "
              "are only read.", _export,
              {"edits": _EDITS, "folder": _PATH, "title": {"type": "string", "minLength": 1, "maxLength": 120},
               "author": _TEXT, "version": {"type": "string", "maxLength": 32}, "description": _TEXT,
               "zip": {"type": "boolean", "default": False}},
              ("edits", "folder", "title"), service="atmosphere_service.export_atmosphere_mod",
              output_folders=("folder",)),
        _tool("atmosphere.mod", READ, "An atmosphere mod CDMW wrote, read from its folder: name, author, version, "
              "the DLC-only files and its edits. Needs no game files.", _mod, {"folder": _PATH}, ("folder",),
              service="atmosphere_service.read_atmosphere_mod"),
    ]


__all__ = ["atmosphere_tools"]
