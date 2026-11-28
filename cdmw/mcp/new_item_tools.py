"""Create New Item's typed tools, including templates, New painting and New ship part.

Create New Item's page is drawn by a helper from Qt controls that are never
shown themselves; a click in the page runs the control's handler. The tools
here use the same controls: the template search box, the template list, and
New painting's own dialog (its frame list, Choose picture..., the texts and
Build mod). ``new_item.state`` also gives the id of the page's controls, so
``app.ui`` lists every step's fields and ``app.ui_act`` fills them.

A painting mod is written where the dialog's own Build writes it: a new
folder inside the folder named, which passes the output path rule.
"""

from __future__ import annotations

from pathlib import Path

from cdmw.mcp.errors import INVALID_ARGUMENTS, UNAVAILABLE, ToolError
from cdmw.mcp.names import EDIT, OUTPUT, READ
from cdmw.mcp.tools import ON_CALL, ON_UI, Tool, object_schema

NOT_OPEN = "Create New Item is not open yet: app_open_tool new_item_studio shows it; ask again when it is built."
NO_PAINTING = "New painting is not open: new_item_painting_open opens it."
NO_SHIP_PART = "New ship part is not open: new_item_ship_part_open opens it."


def _workflow(context):
    from cdmw.ui.shell.lazy_tool_tab import created_tool_widget

    shell = getattr(getattr(context, "window", None), "shell", None)
    tab = created_tool_widget(getattr(shell, "new_item_studio_tab", None))
    return tab, getattr(tab, "workflow", None)


def _act(call, function) -> dict[str, object]:
    from cdmw.mcp.ui_actions import run_action

    outcome = run_action(call.context, function, call.arguments.get("answers"))
    result = outcome.get("result")
    rest = {key: value for key, value in outcome.items() if key != "result" and value}
    return {**(result if isinstance(result, dict) else {"done": True}), **rest}


def _automation(function, window, arguments: dict) -> dict[str, object]:
    try:
        result = function(window, arguments)
    except ValueError as error:
        raise ToolError(INVALID_ARGUMENTS, str(error)) from None
    except RuntimeError as error:
        raise ToolError(UNAVAILABLE, str(error)) from None
    return result if isinstance(result, dict) else {"done": bool(result)}


# ----- the page -------------------------------------------------------------------------
def _state(call) -> dict[str, object]:
    from cdmw.mcp.ui_tree import mirrored_page, widget_id

    context = call.context
    tab, workflow = _workflow(context)
    if workflow is None:
        return {"open": False, "message": NOT_OPEN}
    panel = getattr(workflow, "template_panel", None)
    if panel is None or not getattr(workflow, "_panels_built", True):
        return {"open": True, "ready": False, "message": "Create New Item is still building its pages."}
    controller = getattr(workflow, "controller", None) or getattr(tab, "controller", None)
    matches = panel.matches
    current = matches.currentItem()
    templates = [str(matches.topLevelItem(row).text(0)) for row in range(min(matches.topLevelItemCount(), 200))]
    _page, dialogs = mirrored_page(getattr(context, "window", None))
    state: dict[str, object] = {
        "open": True,
        "ready": bool(getattr(controller, "ready", False)),
        "busy": bool(getattr(controller, "busy", False)),
        "search": panel.filter_edit.text(),
        "templates": templates,
        "template_count": int(matches.topLevelItemCount()),
        "picked": "" if current is None else str(current.text(0)),
        # app_ui with this id lists the page's controls: every step's fields and buttons.
        "controls": widget_id(workflow),
        "dialogs": [{"widget": widget_id(dialog), "title": dialog.windowTitle()} for dialog in dialogs],
    }
    # The step header (WorkflowHeader): its items, the current row and each step's state.
    header = getattr(workflow, "steps", None)
    if header is not None and hasattr(header, "item") and hasattr(header, "currentRow"):
        items = [header.item(index) for index in range(header.count())]
        state["steps"] = [{"index": index, "name": item.text() if item is not None else "",
                           "state": str(getattr(header.stepState(index), "name", "") or "").lower()}
                          for index, item in enumerate(items)]
        row = int(header.currentRow())
        state["step"] = state["steps"][row]["name"] if 0 <= row < len(items) else ""
    return state


SEARCH_WAIT_S = 20.0


def _templates(workflow) -> dict[str, object]:
    matches = workflow.template_panel.matches
    return {"search": workflow.template_panel.filter_edit.text(),
            "template_count": int(matches.topLevelItemCount()),
            "templates": [str(matches.topLevelItem(row).text(0))
                          for row in range(min(matches.topLevelItemCount(), 200))]}


def _search(call) -> dict[str, object]:
    """Types the search and waits for its result: the page searches on a worker, after a
    short pause, so the list right after typing is still the old one."""

    import threading
    import time

    context = call.context
    found = threading.Event()

    def search() -> dict[str, object]:
        _tab, workflow = _workflow(context)
        if workflow is None or getattr(workflow, "template_panel", None) is None:
            raise ToolError(UNAVAILABLE, NOT_OPEN)
        from cdmw.mcp.ui_tree import act

        ready = getattr(getattr(workflow, "controller", None), "template_search_ready", None)
        text = str(call.arguments.get("text") or "")
        if ready is None or workflow.template_panel.filter_edit.text() == text:
            found.set()  # nothing to wait for: the same text starts no new search
        else:
            def arrived(_options, signal=ready) -> None:
                found.set()
                try:
                    signal.disconnect(arrived)
                except (RuntimeError, TypeError):
                    pass

            # Connected after the page's own slot, so the page has shown the rows when this runs.
            ready.connect(arrived)
        act(workflow.template_panel.filter_edit, "set_text", value=str(call.arguments.get("text") or ""),
            window=getattr(context, "window", None), game_folder=context.game_folder())
        return {}

    _act(call, search)
    deadline = time.monotonic() + SEARCH_WAIT_S
    while not found.wait(0.05):
        call.check_cancelled()
        if time.monotonic() > deadline:
            break

    def read() -> dict[str, object]:
        _tab, workflow = _workflow(context)
        return {**_templates(workflow), "searching": not found.is_set()}

    return context.ui_call(read)


def _pick(call) -> dict[str, object]:
    from cdmw.automation.review_commands import new_item_pick

    context = call.context
    a = call.arguments
    if not a.get("match") and a.get("row") is None:
        raise ToolError(INVALID_ARGUMENTS, "Name the template: match (text in its row) or row (its number).")

    def pick() -> dict[str, object]:
        _tab, workflow = _workflow(context)
        if workflow is None or getattr(workflow, "template_panel", None) is None:
            raise ToolError(UNAVAILABLE, NOT_OPEN)
        result = _automation(new_item_pick, getattr(context, "window", None),
                             {"match": a.get("match") or "", "row": a.get("row") or 0})
        if not result.get("picked"):
            raise ToolError(UNAVAILABLE, "No template in the list matches. new_item_search changes the list.")
        return result

    return _act(call, pick)


# ----- New painting -----------------------------------------------------------------------
def _painting_state(call) -> dict[str, object]:
    from cdmw.automation.authoring_commands import painting_state

    return _automation(painting_state, getattr(call.context, "window", None), {})


def _painting_open(call) -> dict[str, object]:
    from cdmw.automation.authoring_commands import painting_open

    context = call.context
    return _act(call, lambda: _automation(painting_open, getattr(context, "window", None), {}))


def _painting_set(call) -> dict[str, object]:
    from cdmw.automation import authoring_commands

    context = call.context
    arguments = {key: value for key, value in call.arguments.items() if value is not None}
    if not arguments.get("add"):
        arguments.pop("add", None)
    for key in ("select", "current"):
        if key in arguments:
            idx = int(arguments[key])
            if idx < 1:
                raise ValueError(f"{key} is 1-based and must be >= 1, got {idx}.")
            arguments[key] = idx - 1
    if "remove" in arguments and isinstance(arguments["remove"], int) and not isinstance(arguments["remove"], bool):
        remove_idx = int(arguments["remove"])
        if remove_idx < 1:
            raise ValueError(f"remove index is 1-based and must be >= 1, got {remove_idx}.")
        arguments["remove"] = remove_idx - 1
    return _act(call, lambda: _automation(authoring_commands.painting_set, getattr(context, "window", None),
                                          arguments))


def _painting_build(call) -> dict[str, object]:
    from cdmw.automation import authoring_commands
    from cdmw.domain.output_paths import OutputPathRefused, check_output_path
    from cdmw.mcp.errors import REFUSED

    context = call.context

    def build() -> dict[str, object]:
        window = getattr(context, "window", None)
        try:
            dialog = authoring_commands._open_dialog(window)
        except RuntimeError:
            raise ToolError(UNAVAILABLE, NO_PAINTING) from None
        folder_arg = str(Path(str(call.arguments["folder"])))
        try:
            check_output_path(folder_arg, game_folder=context.game_folder(), allow_existing=True)
        except OutputPathRefused as refused:
            raise ToolError(REFUSED, str(refused)) from None
        # The folder field, typed as the user types it; the path rule has passed for it.
        dialog.folder.setText(folder_arg)
        folder = dialog.folder.text().strip()
        if not dialog.build_button.isEnabled():
            return {"started": False, "status": dialog.status.text()}
        dialog.build_button.click()
        return {"started": bool(dialog._building), "status": dialog.status.text(), "folder": folder}

    return _act(call, build)


def _painting_close(call) -> dict[str, object]:
    from cdmw.automation.authoring_commands import painting_close

    context = call.context
    return _act(call, lambda: {"closed": bool(painting_close(getattr(context, "window", None), {}))})


# ----- New ship part ----------------------------------------------------------------------
def _ship_dialog(window):
    from cdmw.automation.authoring_commands import _new_item_workflow

    workflow = _new_item_workflow(window) if window is not None else None
    panel = getattr(workflow, "template_panel", None)
    return workflow, panel, getattr(panel, "_ship_part_dialog", None) or getattr(workflow, "ship_part_workspace", None)


def _ship_state_of(dialog) -> dict[str, object]:
    if dialog is None or dialog.isHidden():
        return {"open": False, "message": NO_SHIP_PART}
    part = dialog.current_part()
    lines = dialog.log.toPlainText().splitlines()
    return {"open": True, "listed": dialog.parts.count(), "current": part.item_key if part is not None else None,
            "slot": part.slot if part is not None else "", "hulls": list(part.hulls) if part is not None else [],
            "notes": dialog.notes.text(), "name": dialog.name.text(), "mod_name": dialog.mod_title.text(),
            "cross_hull": dialog.editor.cross_hull.isChecked(),
            "subparts": [dialog.subparts.item(i).text() for i in range(dialog.subparts.count())],
            "status": dialog.status.text(), "can_build": dialog.build_button.isEnabled(), "log": lines[-40:]}


def _ship_part_state(call) -> dict[str, object]:
    return _ship_state_of(_ship_dialog(getattr(call.context, "window", None))[2])


def _ship_part_open(call) -> dict[str, object]:
    context = call.context
    key = call.arguments.get("item_key")

    def open_dialog() -> dict[str, object]:
        window = getattr(context, "window", None)
        if window is None:
            raise ToolError(UNAVAILABLE, NOT_OPEN)
        window.shell._activate_tool_key("new_item_studio")
        workflow, panel, _dialog = _ship_dialog(window)
        if workflow is None:
            return {"open": False, "waiting": "Create New Item is being built."}
        if panel is None or not getattr(workflow, "_panels_built", False):
            return {"open": False, "waiting": "The Template page is being built."}
        controller = workflow.controller
        if controller.snapshot is None:
            if not controller.busy:
                workflow.start_snapshot()
            return {"open": False, "waiting": "Create New Item is reading the archives."}
        panel.open_ship_part_for(int(key) if key else controller.ship_template_key())
        return _ship_state_of(panel._ship_part_dialog)

    return _act(call, open_dialog)


def _ship_part_set(call) -> dict[str, object]:
    from cdmw.domain.ship_parts.catalog import hull
    from cdmw.ui.new_item.ship_part_dialog import KEY_ROLE

    context = call.context
    a = call.arguments

    def fill() -> dict[str, object]:
        dialog = _ship_dialog(getattr(context, "window", None))[2]
        if dialog is None or dialog.isHidden():
            raise ToolError(UNAVAILABLE, NO_SHIP_PART)
        if a.get("item_key") is not None:
            for row in range(dialog.parts.count()):
                if int(dialog.parts.item(row).data(KEY_ROLE)) == int(a["item_key"]):
                    dialog.parts.setCurrentRow(row)
                    break
            else:
                raise ToolError(INVALID_ARGUMENTS, f"New ship part lists no part {a['item_key']}.")
        for field, widget in (("name", dialog.name), ("description", dialog.description),
                              ("mod_name", dialog.mod_title)):
            if a.get(field) is not None:
                widget.setText(str(a[field]))
        if a.get("cross_hull") is not None:
            dialog.editor.cross_hull.setChecked(bool(a["cross_hull"]))
        for name in a.get("hulls") or ():
            found = hull(name)
            if found is None:
                raise ToolError(INVALID_ARGUMENTS, f"Unknown hull {name}.")
            dialog.editor.hull_boxes[found.key].setChecked(True)
        for name in a.get("shops") or ():
            box = dialog.editor.shop_boxes.get(str(name))
            if box is None:
                raise ToolError(INVALID_ARGUMENTS, f"No ship shop {name}.")
            box.setChecked(True)
        return _ship_state_of(dialog)

    return _act(call, fill)


def _ship_part_build(call) -> dict[str, object]:
    from cdmw.domain.output_paths import OutputPathRefused, check_output_path
    from cdmw.mcp.errors import REFUSED

    context = call.context

    def build() -> dict[str, object]:
        dialog = _ship_dialog(getattr(context, "window", None))[2]
        if dialog is None or dialog.isHidden():
            raise ToolError(UNAVAILABLE, NO_SHIP_PART)
        folder = str(Path(str(call.arguments["folder"])))
        try:
            check_output_path(folder, game_folder=context.game_folder(), allow_existing=True)
        except OutputPathRefused as refused:
            raise ToolError(REFUSED, str(refused)) from None
        previous = dialog._choose_folder
        dialog._choose_folder = lambda: folder
        try:
            dialog.build_button.click()
        finally:
            dialog._choose_folder = previous
        return _ship_state_of(dialog)

    return _act(call, build)


def new_item_tools() -> list[Tool]:
    from cdmw.mcp.new_item_advanced import advanced_tool, export_rig_tool
    from cdmw.mcp.new_item_draft import draft_tools
    from cdmw.mcp.new_item_effects import effects_tool
    from cdmw.mcp.new_item_studio import studio_tool
    from cdmw.mcp.new_item_fields import field_tool
    from cdmw.mcp.new_item_files import draft_file_tool
    from cdmw.mcp.new_item_model import model_tool
    from cdmw.mcp.new_item_output import output_tools

    text = {"type": "string", "maxLength": 512}
    return [
        Tool(name="new_item.state", family="new_item", title="Create New Item state",
             description="Create New Item now: whether it is ready, the template search and the templates "
                         "listed, the one picked, and 'controls': the id to give app_ui for every field and "
                         "button of the page's steps (app_ui_act fills and presses them), and its open "
                         "dialogs.",
             input_schema=object_schema(), effect=READ, route="ui:NewItemWorkflow", handler=_state,
             runs_on=ON_UI),
        Tool(name="new_item.search", family="new_item", title="Search templates",
             description="Types into Create New Item's template search, as the user does; returns the "
                         "templates then listed.",
             input_schema=object_schema({"text": text}), effect=EDIT, route="ui:TemplatePanel.filter_edit",
             handler=_search, runs_on=ON_CALL),
        Tool(name="new_item.pick", family="new_item", title="Pick a template",
             description="Picks a template in Create New Item's list, as a click on its row does: 'match' "
                         "(text in the row) or 'row' (its number).",
             input_schema=object_schema({"match": text, "row": {"type": "integer", "minimum": 0}}),
             effect=EDIT, route="ui:TemplatePanel.matches", handler=_pick, runs_on=ON_CALL),
        *draft_tools(),
        field_tool(),
        advanced_tool(),
        export_rig_tool(),
        model_tool(),
        effects_tool(),
        studio_tool(),
        *output_tools(),
        draft_file_tool(),
        Tool(name="new_item.painting_state", family="new_item", title="New painting state",
             description="The New painting dialog as shown: the frames offered, each painting with its frame, "
                         "picture, fit and texts, the mod name and folder, the status line and log, and "
                         "whether Build mod can be pressed.",
             input_schema=object_schema(), effect=READ, route="ui:PaintingDialog", handler=_painting_state,
             runs_on=ON_UI),
        Tool(name="new_item.painting_open", family="new_item", title="Open New painting",
             description="Shows Create New Item and presses New painting... on its Template page. Until the "
                         "page and the archives are ready it says what it waits for ('waiting'): ask again.",
             input_schema=object_schema(), effect=EDIT, route="ui:TemplatePanel.painting_button",
             handler=_painting_open, runs_on=ON_CALL),
        Tool(name="new_item.painting_set", family="new_item", title="Fill New painting",
             description="Fills the shown painting as the user would: 'add' (Add painting first), 'remove' "
                         "(remove a painting by 1-based index or current), 'select'/'current' (select 1-based), "
                         "'frame' (its mesh path or file stem), 'picture' (the file Choose picture... answers with), "
                         "'fit' (fill or whole), 'texts' ({language: {name, description}}), 'mod_name', "
                         "'loose_files' (write decoded files instead of a compact archive), and 'view' (front or 3d).",
             input_schema=object_schema({
                 "add": {"type": "boolean"},
                 "remove": {"type": ["boolean", "integer"]},
                 "select": {"type": "integer", "minimum": 1},
                 "current": {"type": "integer", "minimum": 1},
                 "frame": text,
                 "picture": {"type": "string", "maxLength": 1024},
                 "fit": {"type": "string", "enum": ["fill", "whole"]},
                 "texts": {"type": "object"},
                 "mod_name": text,
                 "loose_files": {"type": "boolean"},
                 "view": {"type": "string", "enum": ["front", "3d"]}}),
             effect=EDIT, route="ui:PaintingDialog", handler=_painting_set, runs_on=ON_CALL),
        Tool(name="new_item.painting_build", family="new_item", title="Build the painting mod",
             description="Presses Build mod in New painting: writes the painting mod into 'folder' itself "
                         "(extending an earlier painting mod in that folder, outside the game). "
                         "new_item_painting_state shows the status and log while it builds.",
             input_schema=object_schema({"folder": {"type": "string", "minLength": 3, "maxLength": 1024}},
                                        ["folder"]),
             effect=OUTPUT, route="ui:PaintingDialog.build_button", handler=_painting_build, runs_on=ON_CALL,
             output_folders=("folder",)),
        Tool(name="new_item.ship_part_state", family="new_item", title="New ship part state",
             description="Experimental: the New ship part dialog as shown: the DLC ship parts listed, the chosen "
                         "template with its slot, hulls and notes, the name, mod name, cross-hull unlock, the "
                         "assembled part's sub-parts, the status line and log, and whether Build can be pressed.",
             input_schema=object_schema(), effect=READ, route="ui:ShipPartDialog", handler=_ship_part_state,
             runs_on=ON_UI),
        Tool(name="new_item.ship_part_open", family="new_item", title="Open New ship part",
             description="Experimental: shows Create New Item and opens New ship part..., on 'item_key' (a DLC ship "
                         "part) or on the picked template. A ship template is copied with its whole gimmick family "
                         "here, never through the item steps. Until the page and archives are ready it says what "
                         "it waits for: ask again.",
             input_schema=object_schema({"item_key": {"type": "integer", "minimum": 1}}), effect=EDIT,
             route="ui:TemplatePanel.ship_part_button", handler=_ship_part_open, runs_on=ON_CALL),
        Tool(name="new_item.ship_part_set", family="new_item", title="Fill New ship part",
             description="Experimental: fills New ship part as the user would: 'item_key' (the template), 'name', "
                         "'description', 'mod_name', 'cross_hull' (the experimental unlock), 'hulls' to add and "
                         "'shops' to sell it at. Stats, materials and meshes are set with app_ui on its controls.",
             input_schema=object_schema({"item_key": {"type": "integer", "minimum": 1}, "name": text,
                                         "description": text, "mod_name": text, "cross_hull": {"type": "boolean"},
                                         "hulls": {"type": "array", "maxItems": 7, "items": text},
                                         "shops": {"type": "array", "maxItems": 16, "items": text}}),
             effect=EDIT, route="ui:ShipPartDialog", handler=_ship_part_set, runs_on=ON_CALL),
        Tool(name="new_item.ship_part_build", family="new_item", title="Build the ship part mod",
             description="Experimental: presses Build DMM mod... in New ship part; the mod is written as a new "
                         "folder inside 'folder' (an existing folder outside the game). Never a .cdmw package. "
                         "new_item_ship_part_state shows the status and log.",
             input_schema=object_schema({"folder": {"type": "string", "minLength": 3, "maxLength": 1024}},
                                        ["folder"]),
             effect=OUTPUT, route="ui:ShipPartDialog.build_button", handler=_ship_part_build, runs_on=ON_CALL,
             output_folders=("folder",)),
        Tool(name="new_item.painting_close", family="new_item", title="Close New painting",
             description="Presses Close in New painting (it cancels a build that is still running, as the "
                         "button does).",
             input_schema=object_schema(), effect=EDIT, route="ui:PaintingDialog.close_button",
             handler=_painting_close, runs_on=ON_CALL),
    ]


__all__ = ["new_item_tools"]
