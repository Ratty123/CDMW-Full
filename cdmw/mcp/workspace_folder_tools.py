"""Read and choose the folder CDMW keeps its workspace in (experimental).

The same choice as Settings > Paths > Workspace folder. A change is only written down;
the next start of CDMW applies it. Like every AI tool this is experimental: a supervised
helper, not a mod maker.
"""

from __future__ import annotations

from cdmw.mcp.errors import INVALID_ARGUMENTS, REFUSED, ToolError
from cdmw.mcp.names import OUTPUT, READ
from cdmw.mcp.rail_actions import BOOL, PATH, choices, page, required, tool
from cdmw.mcp.tools import ON_WORKER


def _group(call):
    return page(call, "settings").workspace_folder_group


def _read(call):
    from cdmw.services.workspace_location import describe_workspace_location

    return {**describe_workspace_location(), "experimental": True}


def _set(call):
    from cdmw.services.workspace_location import WorkspaceLocationError

    action = required(call.arguments, "action")
    folder = call.arguments.get("folder")
    if (action == "choose") != bool(folder):
        raise ToolError(INVALID_ARGUMENTS, "'choose' needs 'folder'; the other actions take none.")

    def run():
        group = _group(call)
        if action == "cancel":
            return group.cancel()
        try:
            return group.choose(folder or None, bring_files=bool(call.arguments.get("bring_files", True)))
        except (OSError, WorkspaceLocationError) as error:
            raise ToolError(REFUSED, str(error)) from None

    return {**call.context.ui_call(run), "experimental": True}


def workspace_folder_tools():
    return [
        tool("app.workspace_folder", READ,
             "Experimental: read which folder CDMW keeps its workspace in (drafts, projects, extracted files, "
             "caches and logs), the default one next to CDMW.exe, and a change waiting for the next start. 'files' "
             "says what that start does with the user's files: move or copy them, let them stay, or use the "
             "existing ones of the new folder.",
             "ui:WorkspaceFolderGroup", _read, runs_on=ON_WORKER),
        tool("app.workspace_folder_set", OUTPUT,
             "Experimental: choose the folder CDMW keeps its workspace in, from the next start of CDMW on. 'choose' "
             "takes an existing 'folder' outside the game and uses folder\\workspace, 'default' goes back to the "
             "folder next to CDMW.exe, 'cancel' forgets a change that has not happened yet. With bring_files (the "
             "default) the next start moves the user's files there, or copies them to another drive. Only when the "
             "user asked for it.",
             "ui:WorkspaceFolderGroup.choose", _set,
             {"action": choices("choose", "default", "cancel"), "folder": PATH, "bring_files": BOOL},
             ("action",), runs_on=ON_WORKER, output_folders=("folder",)),
    ]
