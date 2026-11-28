"""blender_bridge_* tools: the Mesh Editor's Blender Bridge panel, for AI connections.

Every tool sends the panel's own command through the Mesh Editor helper, so
the same checks, Review and one-step Undo apply. Changing tools ask the user
first (EDIT). Install / Update Bridge in Blender changes the user's own
Blender profile and has no tool: it stays the user's click.
"""

from __future__ import annotations

from cdmw.mcp.errors import UNAVAILABLE, ToolError
from cdmw.mcp.names import EDIT, READ
from cdmw.mcp.tools import ON_UI, ON_WORKER, Tool, object_schema

_TOKEN = {"type": "string", "minLength": 8, "maxLength": 64,
          "description": "The review token blender_bridge_status reports for the waiting return."}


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


def blender_bridge_tools() -> list[Tool]:
    def tool(name, title, description, effect, handler, properties=None, required=(), runs_on=ON_WORKER):
        return Tool(name=f"blender_bridge.{name}", family="blender_bridge", title=title, description=description,
                    input_schema=object_schema(properties or {}, list(required)), effect=effect,
                    route=f"helper:cdmw_command blender_bridge_{name}" if effect != READ else "ui:blender_bridge_state",
                    handler=handler, runs_on=runs_on)

    return [
        tool("status", "Blender Bridge status",
             "The open mesh's Blender link: link and sync state, Blender's version, a waiting return and its "
             "Review (per-Part counts, warnings, Fast Apply pauses, review token), and the Blender-first hub.",
             READ, _state, runs_on=ON_UI),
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
              "rig_display": {"type": "string", "enum": ["stick", "hidden", "octahedral"]},
              "material_preview": {"type": "boolean"},
              "pieces": {"type": "array", "items": {"type": "string"}}}),
        tool("review", "Review Blender's return",
             "Verify the return Blender sent and open its Review. With Fast Apply on, a clean same-topology edit "
             "applies at once; any conflict, topology change, Fit bake, heavy cloth move or texture opens Review.",
             EDIT, _send("blender_bridge_review")),
        tool("apply", "Apply Blender's edit",
             "Apply the reviewed return as one Mesh Editor Undo step. 'choice' apply_blender is required when "
             "both sides changed. 'live_edit' also previews it in Live Edit when Live Link is connected.",
             EDIT, _send("blender_bridge_apply", lambda a: {k: a[k] for k in ("token", "choice", "live_edit") if k in a}),
             {"token": _TOKEN, "choice": {"type": "string", "enum": ["apply_blender"]},
              "live_edit": {"type": "boolean"}}, ("token",)),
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
