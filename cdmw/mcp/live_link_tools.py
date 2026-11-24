"""Live Link (Crimson Live Edit) for AI connections: read the game's state, push user-approved previews.

``live_link.status`` and ``live_link.gear`` only read the snapshot the shell's Live Link
poller already holds: what Crimson Live Edit reports (build, ready/busy/paused/lease state,
character, equipped and focused items, live edits) and DMM's runtime mount. They never write.

``live_link.preview`` and ``live_link.clear`` send one Tier-1 preview through Live Edit's
ordinary editor admission, exactly as the studios' "Preview in Live Edit" buttons do. They are
edits, so the user approves each call; a command is sent once and never again, even when its
answer does not come in time (then the result says it may still apply once). The private
acceptance driver's operations are not reachable: only the ten Live Link operations are.
Nothing here writes into the game folder, an archive or a save.
"""

from __future__ import annotations

from pathlib import Path

from cdmw.domain.live_link import protocol as P
from cdmw.mcp.errors import INVALID_ARGUMENTS, UNAVAILABLE, ToolError
from cdmw.mcp.names import EDIT, READ
from cdmw.mcp.rail_actions import PATH, TEXT, choices, required, tool
from cdmw.mcp.tools import ON_WORKER

#: Previews that stage nothing; "import" takes a local GLB or ZIP model in ``model_path``.
DIRECT_OPS = tuple(op for op in P.OPS if op != "import")


def _shell(call):
    def read():
        from cdmw.ui.live_link.hub import live_link_hub

        hub = live_link_hub()
        return hub.snapshot, hub.controller

    return call.context.ui_call(read)


def _snapshot_report(snapshot) -> dict:
    status = snapshot.status or {}
    build = status.get("build", {})
    return {
        "experimental": True, "state": snapshot.state, "message": snapshot.message, "connected": snapshot.connected,
        "chip": snapshot.chip_text(), "game_build": build.get("exe", ""), "live_edit_version": build.get("mod_version", ""),
        "character": status.get("character", ""), "ops": list(snapshot.ops),
        "busy": bool(status.get("state", {}).get("busy", False)), "paused": bool(status.get("state", {}).get("paused", False)),
        "lease_held": bool(status.get("state", {}).get("lease_held", False)),
        "dmm": {"state": snapshot.dmm.get("state", ""), "message": snapshot.dmm.get("message", ""),
                "mods": [row.get("mod", "") for row in snapshot.dmm.get("mods", ())]},
        "installed": bool(snapshot.install and snapshot.install.asi_present),
        "live_link_on": bool(snapshot.install and snapshot.install.live_link),
    }


def _status(call):
    snapshot, _controller = _shell(call)
    return _snapshot_report(snapshot)


def _gear(call):
    from cdmw.services.live_link_service import game_items

    snapshot, _controller = _shell(call)
    return {"experimental": True, "connected": snapshot.connected, "character": (snapshot.status or {}).get("character", ""),
            "items": [{"slot": item.slot, "item_key": item.item_key, "name": item.name, "archive_path": item.archive_path,
                       "focused": item.focused, "source_hash": item.source_hash} for item in game_items(snapshot)],
            "live_edits": dict(snapshot.tweaks)}


def _send(call, spec) -> dict:
    from cdmw.services.live_link_service import run_preview

    snapshot, controller = _shell(call)
    if controller is None:
        raise ToolError(UNAVAILABLE, "Live Link is not running in this CDMW window.")
    if not snapshot.connected:
        raise ToolError(UNAVAILABLE, f"Crimson Live Edit is not connected: {snapshot.message}")
    request = call.context.ui_call(controller.request)
    try:
        outcome = run_preview(request, snapshot, spec, stop_event=call.cancel_event)
    except (OSError, ValueError) as exc:
        raise ToolError(INVALID_ARGUMENTS, str(exc)) from None
    return {"experimental": True, "op": spec.op, "accepted": outcome.accepted, "code": outcome.code,
            "reason": outcome.reason, "command_id": outcome.command_id, "timed_out": outcome.timed_out,
            "sent_once": True}


def _preview(call):
    from cdmw.services.live_link_service import PreviewSpec

    op = required(call.arguments, "op")
    if op not in P.OPS:
        raise ToolError(INVALID_ARGUMENTS, f"{op!r} is not a Live Link operation.")
    args = call.arguments.get("args", {})
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise ToolError(INVALID_ARGUMENTS, "'args' must be an object.")
    if op == "import":
        model = Path(required(call.arguments, "model_path")).expanduser()
        if model.suffix.casefold() not in (".glb", ".zip") or not model.is_file():
            raise ToolError(INVALID_ARGUMENTS, "'model_path' must be an existing .glb or .zip file.")
        spec = PreviewSpec("import", {}, label=f"model {model.name}", stage="model",
                           prepare=lambda _work, _stop: [(model.name, model)])
    else:
        spec = PreviewSpec(op, args, label=op, source_hash=str(call.arguments.get("source_hash", "") or ""))
    return _send(call, spec)


def _clear(call):
    from cdmw.services.live_link_service import PreviewSpec

    return _send(call, PreviewSpec("clear", {}, label="Clear Live Preview"))


def live_link_tools():
    return [
        tool("live_link.status", READ,
             "Experimental: Live Link with Crimson Live Edit (an in-game companion mod installed separately): whether it "
             "is installed and turned on, connected, ready, busy, paused or held by another mod, the game build it runs, "
             "the character, which preview operations it takes now, and what DMM serves at run time. Reads only.",
             "ui:LiveLinkDrawer", _status, {}, runs_on=ON_WORKER),
        tool("live_link.gear", READ,
             "Experimental: the items Crimson Live Edit reports: the one focused in its editor (with its model's "
             "archive path) and the equipped gear (slot, item key, name), plus the focused item's live edits "
             "(placement, material, transparency, carry, effect, move speed). Reads only.",
             "ui:LiveLinkDrawer.gear", _gear, {}, runs_on=ON_WORKER),
        tool("live_link.preview", EDIT,
             "Experimental: send one preview to the running game through Crimson Live Edit's ordinary editor admission "
             "(op: import with model_path to a local .glb or .zip, or original, material, placement, draw, stow, "
             "speed_live, effect_apply, clear, test_field with args as in schemas/live_link_v1.json). The user approves "
             "each call. A command is sent once and never resent; if Live Edit does not answer in time it may still "
             "apply once. Live Edit refuses plainly when it is paused, busy or another mod holds equipment.",
             "ui:LiveLinkPreview", _preview,
             {"op": choices(*P.OPS), "args": {"type": "object"}, "model_path": PATH, "source_hash": TEXT},
             ("op",), runs_on=ON_WORKER),
        tool("live_link.clear", EDIT,
             "Experimental: Clear Live Preview: put the item in the running game back as it was before the previews, "
             "through Crimson Live Edit. The user approves each call; sent once.",
             "ui:LiveLinkPreview.clear", _clear, {}, runs_on=ON_WORKER),
    ]


__all__ = ["live_link_tools"]
