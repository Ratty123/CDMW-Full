"""blender_bridge_* tools: the Mesh Editor's Blender Bridge panel, for AI connections.

Every tool sends the panel's own command through the Mesh Editor helper, so
the same checks, Review and one-step Undo apply. Changing tools ask the user
first (EDIT). Install / Update Bridge in Blender changes the user's own
Blender profile and has no tool: it stays the user's click.

The scene_* tools talk to the CDMW tab inside the connected Blender. They read
its pieces and checks, add models or whole outfits, compare with the originals
and find where the body comes through. Sending and exporting stay the user's click.
"""

from __future__ import annotations

import json
import struct
import time
from pathlib import Path

from cdmw.mcp.errors import FAILED, INVALID_ARGUMENTS, NOT_FOUND, REFUSED, UNAVAILABLE, ToolError
from cdmw.mcp.names import EDIT, READ
from cdmw.mcp.tools import ON_UI, ON_WORKER, Tool, object_schema

_TOKEN = {"type": "string", "minLength": 8, "maxLength": 64,
          "description": "The review token blender_bridge_status reports for the waiting return."}


#: Blender answers from a timer; a long import or a check of every pose holds it back.
SCENE_WAIT_S = 60.0

#: What scene_add calls the kinds of file the search finds. Everything else is a model.
_KIND_OF_EXT = {".outfit": "outfit", ".app_xml": "character", ".paa": "animation"}
_BROWSE_LIMIT = {"type": "integer", "minimum": 1, "maximum": 500}


_PIECE = {"type": "string", "minLength": 1, "maxLength": 256, "description": "A piece's id from blender_bridge_scene."}


def _state(call) -> dict[str, object]:
    from cdmw.mcp.mesh_tools import NO_EDITOR, _session_of

    _facts, session = _session_of(call)
    if session is None:
        raise ToolError(UNAVAILABLE, NO_EDITOR)
    controller = getattr(session, "blender_bridge", None)
    state = controller.state() if controller is not None else {"link": "none", "link_label": "Not linked"}
    from cdmw.ui.mesh_editor import blender_bridge_flow

    hub = blender_bridge_flow._HUB.hub
    state["hub"] = hub.state() if hub is not None else None
    return state


def _send(command: str, arguments_of=lambda a: {}):
    def handler(call) -> dict[str, object]:
        from cdmw.mcp.mesh_edit_tools import _send_output

        outcome = _send_output(call, command, arguments_of(call.arguments))
        try:
            outcome["blender_bridge"] = _state(call)
        except ToolError:
            pass
        return outcome

    return handler


def _current_hub():
    from cdmw.ui.mesh_editor import blender_bridge_flow

    return getattr(blender_bridge_flow._HUB, "hub", None)


def _running_hub(call):
    hub = call.context.ui_call(_current_hub)
    if hub is None:
        raise ToolError(UNAVAILABLE, "Blender Bridge has not been started in CDMW.")
    return hub


def _scene(action: str):
    """A tool that asks the CDMW tab in Blender and waits for its answer."""

    def handler(call) -> dict[str, object]:
        hub = _running_hub(call)
        try:
            number = hub.request_scene(action, call.arguments)
        except RuntimeError as exc:
            raise ToolError(UNAVAILABLE, str(exc)) from None
        deadline = time.monotonic() + SCENE_WAIT_S
        while (answer := hub.take_scene_report(number)) is None:
            call.check_cancelled()
            if time.monotonic() > deadline:
                raise ToolError(FAILED, "Blender did not answer in time. It may be busy, or a dialog may be open.")
            time.sleep(0.05)
        if not answer.get("ok"):
            raise ToolError(REFUSED, str(answer.get("error") or "Blender refused the command."))
        return dict(answer.get("result") or {})

    return handler


def _find(call) -> dict[str, object]:
    """The browse window's own search: models, characters, animations and whole outfits by in-game name."""

    from cdmw.blender_addon.cdmw_blender_bridge.core.names import SLOT_LABELS

    catalog = getattr(_running_hub(call), "catalog", None)
    if catalog is None:
        raise ToolError(UNAVAILABLE, "Load the game archives in CDMW first.")
    found = catalog.search_assets(
        str(call.arguments.get("query") or ""), kind="mesh", category=str(call.arguments.get("category") or "all"),
        ext="all", hide_lods=True, limit=int(call.arguments.get("limit") or 80),
    )
    if found.get("error"):
        raise ToolError(UNAVAILABLE, str(found["error"]))
    rows = []
    for row in found.get("results") or ():
        entry = {"kind": _KIND_OF_EXT.get(str(row.get("ext") or ""), "mesh"), "path": str(row.get("path") or ""),
                 "name": str(row.get("display_name") or row.get("name") or ""), "category": str(row.get("category") or "")}
        if row.get("slots"):
            entry["parts"] = [SLOT_LABELS.get(str(slot), str(slot)) for slot in row["slots"]]
        rows.append(entry)
    return {"total": int(found.get("total", 0) or 0), "assets": rows}


def _hub_status(call) -> dict[str, object]:
    from cdmw.blender_addon.cdmw_blender_bridge.core import protocol

    def _read():
        hub = _current_hub()
        if hub is None:
            return {
                "available": False,
                "addon_version": protocol.ADDON_VERSION,
                "remote_addon_version": "",
                "link": "none",
                "link_id": "",
                "archives_loaded": False,
                "targets": [],
                "pulled_asset_count": 0,
                "pulled_animation_count": 0,
                "pending_mesh_returns": 0,
                "pending_animation_returns": 0,
                "new_item_waiting": False,
                "message": "Blender Bridge hub has not been started.",
            }
        return {"available": True, **hub.state()}

    return call.context.ui_call(_read)


def _pulled_assets(call) -> dict[str, object]:
    query = str(call.arguments.get("query") or "").strip().casefold()

    def _from_hub():
        hub = _current_hub()
        if hub is None:
            return None
        with hub._lock:
            assets = [
                {
                    "asset_id": str(aid),
                    "stem": str(item.get("stem") or aid),
                    "display_name": str(item.get("display_name") or ""),
                    "character_stem": str(item.get("character_stem") or ""),
                    "source_path": str(item.get("source_path") or ""),
                    "sidecar": str(item.get("sidecar") or ""),
                    "local_file": bool(item.get("local_file", False)),
                    "generation": int(item.get("generation", 0) or 0),
                    "package_path": str(item.get("package_path") or ""),
                }
                for aid, item in hub.pulled_assets.items()
            ]
            anims = [
                {
                    "asset_id": str(aid),
                    "clip_name": str(item.get("clip_name") or ""),
                    "source_path": str(item.get("source_path") or ""),
                    "skeleton_path": str(item.get("skeleton_path") or ""),
                }
                for aid, item in hub.pulled_animations.items()
            ]
            return assets, anims, True

    live = call.context.ui_call(_from_hub)
    if live is not None:
        assets, animations, live_hub = live
    else:
        live_hub = False
        animations = []
        assets = []
        try:
            workspace = Path(str(call.context.app_folder()))
        except Exception:
            workspace = None
        if workspace is not None:
            index_path = workspace / "blender_bridge_private" / "pulled_index.json"
            if not index_path.is_file():
                index_path = workspace / "blender_bridge" / "pulled_assets.json"
            if index_path.is_file():
                try:
                    raw = json.loads(index_path.read_text(encoding="utf-8"))
                    for row in raw.get("assets") or ():
                        if isinstance(row, dict):
                            assets.append({
                                "asset_id": str(row.get("asset_id") or ""),
                                "stem": str(row.get("stem") or ""),
                                "display_name": str(row.get("display_name") or ""),
                                "character_stem": str(row.get("character_stem") or ""),
                                "source_path": str(row.get("source_path") or ""),
                                "sidecar": str(row.get("sidecar") or ""),
                                "local_file": bool(row.get("local_file", False)),
                                "generation": int(row.get("generation", 0) or 0),
                                "package_path": str(row.get("package_path") or ""),
                            })
                except (OSError, ValueError):
                    pass

    if query:
        assets = [
            row for row in assets
            if query in f"{row['asset_id']} {row['stem']} {row['display_name']} {row['character_stem']} {row['source_path']}".casefold()
        ]
    return {"hub_active": live_hub, "assets": assets, "animations": animations}


def _read_gltf_json(path: Path) -> tuple[str, dict[str, object]]:
    suffix = path.suffix.casefold()
    raw = path.read_bytes()
    if suffix == ".gltf" or (raw[:1] == b"{" and suffix != ".glb"):
        try:
            doc = json.loads(raw.decode("utf-8"))
            if not isinstance(doc, dict):
                raise ValueError("Root JSON value is not an object.")
            return "gltf", doc
        except Exception as exc:
            raise ToolError(INVALID_ARGUMENTS, f"Invalid .gltf file '{path}': {exc}") from None
    if len(raw) < 20 or raw[:4] != b"glTF":
        raise ToolError(INVALID_ARGUMENTS, f"'{path}' is not a valid glTF/GLB binary.")
    chunk_len, chunk_type = struct.unpack_from("<I4s", raw, 12)
    if chunk_type != b"JSON" or 20 + chunk_len > len(raw):
        raise ToolError(INVALID_ARGUMENTS, f"'{path}' has no readable glTF JSON chunk.")
    try:
        doc = json.loads(raw[20:20 + chunk_len].decode("utf-8"))
        if not isinstance(doc, dict):
            raise ValueError("Root glTF JSON is not an object.")
        return "glb", doc
    except Exception as exc:
        raise ToolError(INVALID_ARGUMENTS, f"Malformed glTF JSON in '{path}': {exc}") from None


def _cdmw_extras(obj: object) -> dict[str, object]:
    extras = obj.get("extras") if isinstance(obj, dict) else None
    if not isinstance(extras, dict):
        return {}
    return {str(k): v for k, v in extras.items() if str(k).startswith("cdmw")}


def _inspect_provenance(call) -> dict[str, object]:
    path = Path(str(call.arguments["path"]))
    if not path.is_file():
        raise ToolError(NOT_FOUND, f"No GLB/glTF file at '{path}'.")
    fmt, doc = _read_gltf_json(path)
    asset = doc.get("asset") or {}
    asset_extras = asset.get("extras") if isinstance(asset, dict) and isinstance(asset.get("extras"), dict) else {}
    nodes = [
        {"name": str(node.get("name") or ""), "extras": found}
        for node in (doc.get("nodes") or ())
        if (found := _cdmw_extras(node))
    ]
    meshes = [
        {"name": str(mesh.get("name") or ""), "extras": found}
        for mesh in (doc.get("meshes") or ())
        if (found := _cdmw_extras(mesh))
    ]
    materials = [
        {"name": str(mat.get("name") or ""), "extras": found}
        for mat in (doc.get("materials") or ())
        if (found := _cdmw_extras(mat))
    ]
    return {
        "path": str(path),
        "format": fmt,
        "has_cdmw_provenance": bool(
            _cdmw_extras(asset if isinstance(asset, dict) else {}) or nodes or meshes or materials
        ),
        "asset_extras": {str(k): v for k, v in asset_extras.items()},
        "nodes": nodes,
        "meshes": meshes,
        "materials": materials,
    }


def blender_bridge_tools() -> list[Tool]:
    from cdmw.blender_addon.cdmw_blender_bridge.core.protocol import BROWSE_CATEGORIES, BROWSE_KINDS, RIG_DISPLAY_MODES

    def tool(name, title, description, effect, handler, properties=None, required=(), runs_on=ON_WORKER, route="",
             **kwargs):
        route = route or (f"ui:blender_bridge_{name}" if effect == READ
                          else f"helper:cdmw_command blender_bridge_{name}")
        return Tool(name=f"blender_bridge.{name}", family="blender_bridge", title=title, description=description,
                    input_schema=object_schema(properties or {}, list(required)), effect=effect, route=route,
                    handler=handler, runs_on=runs_on, **kwargs)

    return [
        tool("status", "Blender Bridge status",
             "The open mesh's Blender link: link and sync state, Blender's version, a waiting return and its "
             "Review (per-Part counts, warnings, Fast Apply pauses, review token), and the Blender-first hub.",
             READ, _state, runs_on=ON_UI),
        tool("hub_status", "Blender Bridge Hub status",
             "Read the Blender-first CDMW hub state: link status, add-on version parity, loaded archive flag, "
             "pull targets, and pending hub returns.",
             READ, _hub_status, runs_on=ON_WORKER),
        tool("pulled_assets", "List pulled Blender Bridge assets",
             "List assets and animations pulled through the Blender-first CDMW hub (live session or persisted "
             "pulled_assets index), optionally filtered by query.",
             READ, _pulled_assets, {"query": {"type": "string", "maxLength": 256}},
             runs_on=ON_WORKER, paged="assets"),
        tool("inspect_provenance", "Inspect GLB/glTF CDMW provenance",
             "Read cdmw_* extras provenance metadata embedded in a local .glb or .gltf file (source PAC, "
             "material sidecar, part facts, asset id, bridge version) without starting Blender.",
             READ, _inspect_provenance, {"path": {"type": "string", "minLength": 1, "maxLength": 1024}},
             ("path",), runs_on=ON_WORKER),
        tool("find", "Find something to add to Blender",
             "Experimental: search what the Blender panel can add: models, characters, animations and, with "
             "category sets, whole outfits and worn items by their in-game name. Give a row's kind and path to "
             "scene_add.",
             READ, _find,
             {"query": {"type": "string", "maxLength": 256},
              "category": {"type": "string", "enum": list(BROWSE_CATEGORIES)}, "limit": _BROWSE_LIMIT}),
        tool("scene", "Blender scene",
             "Experimental: what is in the connected Blender: each piece with its state, problems and hidden flag, "
             "the pose, the bodies, imports still running, and the last error or notice.",
             READ, _scene("report")),
        tool("scene_fit", "Check the fit in Blender",
             "Experimental: for each game piece in Blender, how many points moved, the largest move in metres and "
             "the triangle count against the original. With a character body in the scene also how many points of "
             "the body come through the clothes, per piece and, with poses, in every test pose. Changes nothing.",
             READ, _scene("fit"), {"poses": {"type": "boolean"}}),
        tool("scene_add", "Add to the Blender scene",
             "Experimental: import a model, character, animation or whole outfit into the connected Blender, as Add "
             "to Scene does. on_existing says what happens to a piece that is already there: keep the edited one, "
             "replace it, or add a second copy. Kind body with path Kliff, Damiane or Oongka adds that character's "
             "body and rig. Returns at once; scene shows the progress.",
             EDIT, _scene("add"),
             {"kind": {"type": "string", "enum": [*sorted(BROWSE_KINDS), "body"]},
              "path": {"type": "string", "minLength": 1, "maxLength": 512},
              "name": {"type": "string", "maxLength": 256},
              "on_existing": {"type": "string", "enum": ["keep", "replace", "copy"]},
              "load_textures": {"type": "boolean"}}, ("kind", "path"), route="ui:blender_bridge_scene_add"),
        tool("scene_show", "Show original, clipping or rig in Blender",
             "Experimental: turn the see-through original of a piece on or off, and the marks where the body comes "
             "through the clothes. rig_display chooses how the rigs are drawn: connected (lines from each bone to "
             "the next, the default), stick, octahedral or hidden. Only the view in Blender changes.",
             EDIT, _scene("show"),
             {"piece": _PIECE, "original": {"type": "boolean"}, "clipping": {"type": "boolean"},
              "rig_display": {"type": "string", "enum": list(RIG_DISPLAY_MODES)}},
             route="ui:blender_bridge_scene_show"),
        tool("scene_restore", "Go back to the original in Blender",
             "Experimental: give a piece in Blender back the shape, weights and position it came with. Painted "
             "textures stay, and Undo in Blender brings the edit back.",
             EDIT, _scene("restore"), {"piece": _PIECE}, ("piece",), route="ui:blender_bridge_scene_restore"),
        tool("edit", "Edit in Blender",
             "Edit in Blender: send the open mesh to the linked Blender, or start the user's saved Blender with "
             "the CDMW Bridge. Nothing in the mesh changes until a return is reviewed and applied.",
             EDIT, _send("blender_bridge_edit", lambda a: {
                 k: a[k] for k in ("include_textures", "include_rig", "include_poses", "rig_display",
                                   "material_preview", "pieces") if k in a
             }),
             {"include_textures": {"type": "boolean"},
              "include_rig": {"type": "boolean"},
              "include_poses": {"type": "boolean"},
              "rig_display": {"type": "string", "enum": list(RIG_DISPLAY_MODES)},
              "material_preview": {"type": "boolean"},
              "pieces": {"type": "array", "items": {"type": "string"}}}),
        tool("review", "Review Blender's return",
             "Verify the return Blender sent and open its Review. With Fast Apply on, a clean same-topology edit "
             "applies at once; any conflict, topology change, Fit bake, heavy cloth move or texture opens Review.",
             EDIT, _send("blender_bridge_review")),
        tool("apply", "Apply Blender's edit",
             "Apply the reviewed return as one Mesh Editor Undo step. 'choice' apply_blender is required when "
             "both sides changed. 'skip_textures' leaves out the textures Blender sent and applies the rest, for "
             "when CDMW cannot tell which game texture one of them belongs to.",
             EDIT, _send("blender_bridge_apply",
                         lambda a: {k: a[k] for k in ("token", "choice", "skip_textures") if k in a}),
             {"token": _TOKEN, "choice": {"type": "string", "enum": ["apply_blender"]},
              "skip_textures": {"type": "boolean"}}, ("token",)),
        tool("discard", "Discard Blender's return",
             "Discard the waiting return; the mesh is unchanged and Blender is told.",
             EDIT, _send("blender_bridge_discard")),
        tool("update_blender", "Update Blender instead",
             "Send CDMW's current mesh to Blender in place of the waiting return (the return is superseded).",
             EDIT, _send("blender_bridge_update_blender")),
        tool("fast_apply", "Fast Apply",
             "Turn Fast Apply (clean edits) on or off for this mesh's Blender link.",
             EDIT, _send("blender_bridge_fast_apply", lambda a: {"enabled": bool(a["enabled"])}),
             {"enabled": {"type": "boolean"}}, ("enabled",)),
    ]


__all__ = ["blender_bridge_tools"]
