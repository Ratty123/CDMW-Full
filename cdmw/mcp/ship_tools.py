"""The `ship.` tools (experimental): the DLC's ship parts, `ship_recipe` plans and ship mods.

Service tools read the game's 102 DLC ship parts through their gimmick graphs (cached
per set of archive tables), dry-run a `ship_recipe` (what it would write, which keys a
clone would get, every warning and refusal) without writing anything, write a DMM mod
and read one back. `ship.workspace` shows Prefabs & World > Ship Parts and reports what
it shows; `ship.queue` puts overrides into the page (or opens Create New Item's New ship
part on a donor) so the user reviews them before anything is exported.

Recipes use the `ship_recipe` JSON shape (`ShipRecipe.to_data`, version 1)::

    {"overrides": [{"item_key": 1005571, "stats": [{"level": 0, "status_key": ..., "value": ...}],
                    "prices": [{"currency": 1, "price": ...}], "hulls": ["large"],
                    "materials": [{"parameter": "_baseColorTexture", "value": "object/texture/x.dds",
                                   "kind": "texture", "gimmick": 0, "file": "", "material": ""}],
                    "shops": ["Store_Del_Shipitem_01"]}],
     "clones": [{"donor": 1005584, "names": {"eng": "Gold Prow"}, "edit": {...}}]}

Mesh replacements name local files and are taken only from the app's own controls.
Reads run without asking; queue asks as an edit, export as an output. Nothing writes into
the game folder or DMM's own files. Experimental and untested in game.
"""

from __future__ import annotations

from cdmw.mcp.errors import INVALID_ARGUMENTS, NOT_FOUND, UNAVAILABLE, ToolError
from cdmw.mcp.names import EDIT, OUTPUT, READ
from cdmw.mcp.tools import ON_WORKER, Tool, object_schema

EXPERIMENTAL = "Experimental: "
TAB = "new_item_studio"
PAGE = "ship_parts"
_TEXT = {"type": "string", "maxLength": 1024}
_PATH = {**_TEXT, "minLength": 1}
_KEY = {"type": "integer", "minimum": 1, "maximum": 0xFFFFFFFF}
_RECIPE = {"type": "object", "description": "A ship_recipe: {overrides: [...], clones: [...]} as ship_parts and "
                                            "ship_part describe them."}


def _ready(context, stop_event=None):
    from cdmw.services.ship_parts_service import ShipPartsError, open_ship_catalog

    root = context.game_folder()
    if not root:
        raise ToolError(UNAVAILABLE, "No game folder is set: the user sets it in Settings > Paths.")
    try:
        return open_ship_catalog(root, stop_event=stop_event)
    except ShipPartsError as exc:
        raise ToolError(UNAVAILABLE, str(exc)) from None


def _recipe(arguments):
    from cdmw.domain.ship_parts.recipe import RECIPE_SCHEMA, RECIPE_VERSION, RecipeError, recipe_from_data

    given = dict(arguments.get("recipe") or {})
    for edit in [*given.get("overrides", ()), *(clone.get("edit", {}) for clone in given.get("clones", ()))]:
        if isinstance(edit, dict) and edit.get("meshes"):
            raise ToolError(INVALID_ARGUMENTS, "meshes name local files and are not taken from a tool; choose the "
                                               "replacement mesh in the Ship Parts page or New ship part.")
    try:
        return recipe_from_data({"schema": RECIPE_SCHEMA, "version": RECIPE_VERSION, **given})
    except RecipeError as exc:
        raise ToolError(INVALID_ARGUMENTS, str(exc)) from None


def _errors(function):
    def run(call):
        from cdmw.services.ship_parts_service import ShipPartsError

        try:
            return function(call)
        except ShipPartsError as exc:
            raise ToolError(INVALID_ARGUMENTS, str(exc)) from None
    return run


def _part_row(part) -> dict:
    return {"item_key": part.item_key, "name": part.name, "string_key": part.string_key, "slot": part.slot,
            "hulls": list(part.hulls), "pipeline": part.pipeline, "docking": part.graph.docking_form,
            "gimmicks": list(part.graph.gimmick_keys), "missing_textures": len(part.graph.missing)}


def _node(instance_or_node, depth=0) -> dict:
    node = getattr(instance_or_node, "node", instance_or_node)
    row = {"prefab": node.path, "exists": node.exists, "decoded": node.walk_complete, "meshes": list(node.meshes),
           "materials": list(node.sidecars), "companions": list(node.companions), "sockets": list(node.sockets)}
    transform = getattr(instance_or_node, "transform", None)
    if transform is not None:
        row["transform"] = {"scale": list(transform.scale), "rotation": list(transform.rotation),
                            "translation": list(transform.translation)}
    if node.note:
        row["note"] = node.note
    if depth < 6:
        row["children"] = [_node(child, depth + 1) for child in node.children]
    return row


# --- service tools --------------------------------------------------------------------


@_errors
def _parts(call):
    from cdmw.domain.ship_parts.catalog import HULLS, SHIP_SLOTS

    _source, catalog = _ready(call.context, call.cancel_event)
    a = call.arguments
    rows = [_part_row(part) for part in catalog.filtered(str(a.get("slot") or ""), str(a.get("hull") or ""),
                                                          str(a.get("text") or ""))]
    return {"parts": rows, "slots": [item.name for item in SHIP_SLOTS], "hulls": [item.key for item in HULLS],
            "shops": [{"key": shop.key, "name": shop.name, "table": shop.table} for shop in catalog.shops],
            "note": "Experimental and untested in game. Every ship part is DLC content; the archives are only read."}


@_errors
def _part(call):
    from cdmw.domain.ship_parts.catalog import HULLS
    from cdmw.domain.ship_parts.hulls import HullUnlockRefused, plan_hull_unlock

    _source, catalog = _ready(call.context, call.cancel_event)
    part = catalog.part(int(call.arguments["item_key"]))
    hulls = {}
    for item in HULLS:
        if item.key in part.hulls:
            hulls[item.key] = "shipped"
            continue
        try:
            unlock = plan_hull_unlock(part.facts(), (item.key,), catalog.facts())
            hulls[item.key] = f"unlock from {unlock.donors[item.key]}"
        except HullUnlockRefused as exc:
            hulls[item.key] = f"refused: {exc}"
    return {**_part_row(part),
            "stats": [{"level": s.level, "status_key": s.status_key, "name": s.name, "value": s.value}
                      for s in part.stats],
            "prices": [{"currency": currency, "price": price} for currency, price in part.prices],
            "docking": [{"gimmick": b.gimmick, "socket": b.parent_socket, "field": b.field} for b in part.graph.bindings],
            "tree": [{"gimmick": node.key, "role": node.role, "prefab_value": node.prefab_value,
                      "root": _node(node.root) if node.root is not None else None} for node in part.graph.gimmicks],
            "missing": list(part.graph.missing), "cross_hull": hulls,
            "shared_files": {path: list(keys) for path, keys in catalog.users.items()
                             if part.item_key in keys and len(keys) > 1 and path in part.graph.sidecars()}}


@_errors
def _plan(call):
    from cdmw.services.ship_parts_service import plan_ship_mod

    source, catalog = _ready(call.context, call.cancel_event)
    plan = plan_ship_mod(source, catalog, _recipe(call.arguments), stop_event=call.cancel_event)
    return {"summary": list(plan.summary), "warnings": list(plan.warnings), "changed": sorted(plan.patches),
            "added": sorted(plan.additions), "operations": plan.operations,
            "clones": {key: {"item_key": value["item_key"], "gimmicks": value["gimmicks"]}
                       for key, value in plan.clones.items()},
            "note": "Nothing was written. ship_export writes it; ship_queue puts it in the page for review."}


@_errors
def _export(call):
    from cdmw.mcp.rail_actions import output
    from cdmw.services.ship_parts_service import export_ship_mod, plan_ship_mod

    a = call.arguments
    folder = output(call, a["folder"], folder=True)
    source, catalog = _ready(call.context, call.cancel_event)
    plan = plan_ship_mod(source, catalog, _recipe(a), stop_event=call.cancel_event)
    result = export_ship_mod(plan, source, parent=folder, title=a["title"], author=str(a.get("author") or ""),
                             version=str(a.get("version") or "1.0"), description=str(a.get("description") or ""),
                             make_zip=bool(a.get("zip")), stop_event=call.cancel_event)
    return {"folder": str(result.folder), "replaced": result.replaced, "files": list(result.paths),
            "shop_operations": str(result.operations_file) if result.operations_file else "",
            "clones": {key: value["item_key"] for key, value in plan.clones.items()},
            "zip": str(result.zip_path) if result.zip_path else "",
            "note": "Add the folder in DMM 5.2.2 or newer and enable it. Experimental: untested in game."}


@_errors
def _mod(call):
    from cdmw.services.ship_parts_service import read_ship_mod

    recipe, manifest = read_ship_mod(call.arguments["folder"])
    return {"title": manifest.get("title", ""), "author": manifest.get("author", ""),
            "version": manifest.get("version", ""), "clones": manifest.get("clones", {}),
            "minimum_dmm": manifest.get("minimum_dmm", ""), "recipe": recipe.to_data()}


# --- the page ---------------------------------------------------------------------------


def _ship_page(call, *, show=True):
    from cdmw.mcp.rail_actions import page

    studio = page(call, TAB)
    if show:
        call.context.window.shell._activate_tool_key(TAB)
    workflow = getattr(studio, "workflow", studio)
    if hasattr(workflow, "open_ship_parts"):
        workflow.open_ship_parts(mode="override")
    ws = getattr(workflow, "ship_part_workspace", None)
    found = ws.ensure_override_page() if ws is not None and hasattr(ws, "ensure_override_page") else None
    if found is None and hasattr(studio, "stack") and hasattr(studio, "page_keys") and PAGE in studio.page_keys:
        # Fallback for legacy test harnesses hosting ShipPartsPage on a stacked workspace.
        studio.show_page(PAGE)
        slot = studio.stack.widget(studio.page_keys.index(PAGE))
        found = slot.fill() if hasattr(slot, "fill") else slot
    if found is None:
        if hasattr(workflow, "open_ship_parts") and ws is None:
            raise ToolError(UNAVAILABLE, "Create New Item is still loading its archives; try again shortly.")
        raise ToolError(UNAVAILABLE, "The Ship Parts page could not be built.")
    return found


def page_state(page) -> dict:
    current = page.current_part()
    return {"loading": page.loading, "ready": page.catalog is not None, "status": page.status.text(),
            "current": current.item_key if current is not None else None,
            "listed": page.parts.count(), "recipe": page.recipe.to_data(),
            "overridden": [edit.item_key for edit in page.recipe.overrides],
            "subparts": [page.subparts.item(i).text() for i in range(page.subparts.count())],
            "preview": page.viewport_status.text()}


def _workspace(call):
    from cdmw.mcp.rail_actions import ui

    arguments = call.arguments

    def operation():
        page = _ship_page(call, show=arguments.get("open", True))
        if arguments.get("item_key"):
            if page.catalog is None:
                raise ToolError(UNAVAILABLE, "The ship parts are still being read; try again shortly.")
            if not page.select_part(int(arguments["item_key"])):
                raise ToolError(NOT_FOUND, f"The page lists no ship part {arguments['item_key']}.")
        return page_state(page)

    return ui(call, operation)


def _queue(call):
    from cdmw.mcp.rail_actions import ui
    from cdmw.domain.ship_parts.recipe import merge_recipes

    arguments = call.arguments
    recipe = _recipe(arguments)

    def operation():
        page = _ship_page(call)
        if page.catalog is None:
            raise ToolError(UNAVAILABLE, "The ship parts are still being read; try again shortly.")
        unknown = [edit.item_key for edit in recipe.overrides if not page.catalog.has_part(edit.item_key)]
        if unknown:
            raise ToolError(NOT_FOUND, f"Not ship parts of this game: {unknown}.")
        if recipe.overrides:
            merged = merge_recipes([("page", page.recipe), ("queued", type(recipe)(overrides=recipe.overrides))])
            if merged.conflicts:
                raise ToolError(INVALID_ARGUMENTS, "; ".join(conflict.text for conflict in merged.conflicts))
            page.set_recipe(type(recipe)(title=page.recipe.title, overrides=merged.recipe.overrides,
                                         clones=page.recipe.clones),
                            "Overrides queued by an AI connection; review them before exporting.")
        if recipe.clones:
            clone = recipe.clones[0]
            page.actions.clone and page.actions.clone(clone.donor)
        return {**page_state(page), "clone_opened": recipe.clones[0].donor if recipe.clones else None}

    return ui(call, operation)


def _tool(name, effect, description, handler, properties=None, required=(), **options):
    options.setdefault("runs_on", ON_WORKER)
    return Tool(name=name, family="ship", title=name, description=EXPERIMENTAL + description,
                input_schema=object_schema(properties, required), effect=effect,
                route=f"service:cdmw.services.{options.pop('service')}", handler=handler,
                keywords=("ship", "sail", "dlc", "experimental"), **options)


def ship_tools() -> list[Tool]:
    from cdmw.domain.ship_parts.catalog import HULLS, SHIP_SLOTS
    from cdmw.mcp.rail_actions import tool

    slots = ["", *(item.name for item in SHIP_SLOTS)]
    hulls = ["", *(item.key for item in HULLS)]
    return [
        tool("ship.workspace", READ, EXPERIMENTAL + "Create New Item > Ship Parts (Override): show it, optionally on a "
             "part (item_key), and return what it shows: whether the parts are read, the chosen part, its sub-parts, "
             "the overrides held (a recipe) and the status. ship_queue puts overrides there for the user to review.",
             "ui:ShipPartsPage", _workspace, {"open": {"type": "boolean", "default": True}, "item_key": _KEY},
             keywords=("ship", "sail", "experimental", "create new item")),
        tool("ship.queue", EDIT, EXPERIMENTAL + "Put a recipe's overrides into the Ship Parts page (joined with what "
             "it holds; a value set differently is refused) and, for a recipe with clones, open Create New Item's "
             "New ship part on the first clone's donor. Nothing is written: the user reviews and exports.",
             "ui:ShipPartsPage.recipe", _queue, {"recipe": _RECIPE}, ("recipe",),
             keywords=("ship", "sail", "experimental", "prefabs & world")),
        _tool("ship.parts", READ, "The game's DLC ship parts (102 on the 2026-11 game) with slot, hulls, rigged or "
              "static model, docking form and gimmick keys, filtered by slot, hull or text; plus the slots, hulls "
              "and ship shops. Needs the game folder set.", _parts,
              {"slot": {"type": "string", "enum": slots}, "hull": {"type": "string", "enum": hulls}, "text": _TEXT},
              service="ship_parts_service.load_ship_catalog", paged="parts"),
        _tool("ship.part", READ, "One ship part in full: stats, prices, docking sockets, each gimmick's prefab tree "
              "(child prefabs with their transforms, meshes, material files, physics companions), textures the "
              "archives lack, material files other parts share, and per hull whether a cross-hull unlock is backed "
              "by a shipped donor or refused.", _part, {"item_key": _KEY}, ("item_key",),
              service="ship_parts_service.load_ship_catalog"),
        _tool("ship.plan", READ, "Dry-run a ship_recipe: the summary, warnings, changed and new files, DMM shop "
              "operations and the keys each clone would get, or the refusal. Writes nothing.", _plan,
              {"recipe": _RECIPE}, ("recipe",), service="ship_parts_service.plan_ship_mod"),
        _tool("ship.export", OUTPUT, "Write a ship_recipe as the DMM mod 'title' in 'folder' (DMM's mods folder or "
              "another folder), the recipe kept in manifest.json so Ship Parts reopens it. A mod of that name CDMW "
              "wrote is replaced; any other folder is refused. Never a .cdmw package; the game is only read.",
              _export, {"recipe": _RECIPE, "folder": _PATH,
                        "title": {"type": "string", "minLength": 1, "maxLength": 120}, "author": _TEXT,
                        "version": {"type": "string", "maxLength": 32}, "description": _TEXT,
                        "zip": {"type": "boolean", "default": False}},
              ("recipe", "folder", "title"), service="ship_parts_service.export_ship_mod",
              output_folders=("folder",)),
        _tool("ship.mod", READ, "A ship-part mod CDMW wrote, read from its folder: name, author, version, the keys "
              "of its clones and its recipe. Needs no game files.", _mod, {"folder": _PATH}, ("folder",),
              service="ship_parts_service.read_ship_mod"),
    ]


__all__ = ["page_state", "ship_tools"]
