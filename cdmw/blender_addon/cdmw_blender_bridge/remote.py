"""What an AI connection may ask of this Blender through CDMW (experimental).

CDMW sends a `scene_command`; the answer goes back as one `scene_report`. The commands do what the
CDMW tab does and nothing more. They never send, export or delete anything.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

import bpy

from . import blender_io, clipping, originals, pieces, poses, ui
from .core.names import STARTER_BODIES
from .core.protocol import RIG_DISPLAY_MODES

_ON_EXISTING = ("keep", "replace", "copy")


class CommandError(ValueError):
    """The command does not fit what is in the scene; the text says why."""


def run(session, body: Mapping[str, Any]) -> dict[str, Any]:
    """Carry out one command. Problems come back as text instead of closing the link."""

    action = str(body.get("action") or "")
    answer = {"request_id": int(body.get("request_id") or 0), "action": action}
    handler = _HANDLERS.get(action)
    if handler is None:
        return {**answer, "ok": False, "error": f"This add-on does not know {action!r}."}
    try:
        result = handler(session, dict(body.get("arguments") or {}))
    except CommandError as exc:
        return {**answer, "ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001 - a failed command must not close the link
        return {**answer, "ok": False, "error": f"{type(exc).__name__}: {exc}"}
    return {**answer, "ok": True, "result": result}


# -- reading --------------------------------------------------------------------

def _piece(row) -> dict[str, Any]:
    state, blocking = pieces.describe(row)
    issues = pieces.report_for(row).get("issues", ())
    return {
        "id": row.key, "name": row.label, "kind": row.kind, "source_path": row.source_path, "state": state,
        "blocking": blocking, "hidden": row.hidden, "meshes": [*row.parts, *row.extras],
        "problems": [{"severity": str(issue.get("severity", "")), "mesh": str(issue.get("part") or ""),
                      "text": str(issue.get("message") or "")} for issue in issues][:20],
    }


def _parts_of(session) -> list:
    return blender_io.tagged_parts(session.link_id)


def report(session, _arguments: Mapping[str, Any]) -> dict[str, Any]:
    pieces.refresh(force=True)
    batch = session.batch_status()
    chosen = pieces.selected()
    state = getattr(bpy.context.scene, "cdmw_bridge", None)
    return {
        "pieces": [_piece(row) for row in pieces.rows()],
        "selected": chosen.key if chosen is not None else "",
        "mode": str(getattr(bpy.context, "mode", "")),
        "pose": poses.active_pose(_parts_of(session)),
        "poses": poses.pose_names(session.package),
        "bodies": [obj.name for obj in clipping.bodies()],
        "importing": batch,
        "error": session.last_error,
        "notice": session.notice,
        "clipping_shown": clipping.is_on(),
        "rig_display": str(getattr(state, "rig_display", "")),
    }


def _row(arguments: Mapping[str, Any]):
    pieces.refresh(force=True)
    wanted = str(arguments.get("piece") or "").strip()
    found = [row for row in pieces.rows() if row.kind == "game"]
    if not wanted:
        chosen = pieces.selected()
        if chosen is not None and chosen.kind == "game":
            return chosen
        raise CommandError("Name a piece; the scene report lists them.")
    row = next((row for row in found if wanted in (row.key, row.id)), None)
    if row is None:
        raise CommandError(f"There is no game piece {wanted!r} in the Blender scene.")
    return row


def fit(session, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """How far each piece moved from its original and where the body comes through. Nothing is changed."""

    pieces.refresh(force=True)
    rows = [row for row in pieces.rows() if row.kind == "game"]
    answer: dict[str, Any] = {
        "pieces": [{"id": row.key, "name": row.label, **originals.difference(row.objects(extras=False)),
                    "has_original": originals.has_original(row.objects(extras=False))} for row in rows],
        "bodies": [obj.name for obj in clipping.bodies()],
    }
    if not answer["bodies"]:
        answer["note"] = "Add Kliff, Damiane or Oongka to the scene to check where the body comes through."
        return answer
    found = clipping.measure()
    answer["body_points_through"] = found.count
    answer["also_in_the_original"] = len(found.before)
    answer["by_piece"] = dict(found.by_piece)
    if arguments.get("poses"):
        if getattr(bpy.context, "mode", "OBJECT") != "OBJECT":
            answer["note"] = "The test poses can be checked in Object Mode only."
        else:
            answer["by_pose"] = clipping.check_poses(_parts_of(session), session.package)
    return answer


# -- changing ---------------------------------------------------------------------

def add(session, arguments: Mapping[str, Any]) -> dict[str, Any]:
    kind, path = str(arguments.get("kind") or "mesh"), str(arguments.get("path") or "").strip()
    choice = str(arguments.get("on_existing") or "keep")
    if not path:
        raise CommandError("Name the archive path to add.")
    if choice not in _ON_EXISTING:
        raise CommandError(f"on_existing is one of {', '.join(_ON_EXISTING)}.")
    if not session.archives_loaded:
        raise CommandError("CDMW has not loaded the game archives yet.")
    if kind == "body":
        target = next((name for name, label in STARTER_BODIES.items() if path.lower() == label.lower()), path)
        if target not in STARTER_BODIES and target not in ui._link_targets(session.link_id):
            raise CommandError(f"A body is one of {', '.join(STARTER_BODIES.values())}.")
        session.pull_rig(target)
        return {"importing": session.batch_status()}
    options = ui._pull_options(getattr(bpy.context.scene, "cdmw_bridge", None))
    if arguments.get("load_textures") is not None:
        options["load_textures"] = bool(arguments["load_textures"])
    options["on_existing"] = choice
    item = {"kind": kind, "path": path, "label": str(arguments.get("name") or "")}
    if not session.pull_batch([item], options=options):
        raise CommandError("That is already being added.")
    return {"importing": session.batch_status()}


def show(session, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Switch the see-through original of a piece, the marks where the body comes through, or how rigs are drawn."""

    answer: dict[str, Any] = {}
    if arguments.get("original") is not None:
        row = _row(arguments)
        if arguments["original"]:
            if not originals.show(row.objects(extras=False), row.key):
                raise CommandError("This piece came from an older version and has no original to show.")
        else:
            originals.hide(row.key)
        answer["original_shown"] = {"piece": row.key, "shown": bool(originals.ghosts(row.key))}
    if arguments.get("clipping") is not None:
        if arguments["clipping"]:
            if not clipping.bodies():
                raise CommandError("Add Kliff, Damiane or Oongka first; the clothes are compared with their body.")
            found = clipping.turn_on()
            answer["body_points_through"] = found.count
        else:
            clipping.turn_off()
        answer["clipping_shown"] = clipping.is_on()
    if arguments.get("rig_display") is not None:
        mode = str(arguments["rig_display"])
        state = getattr(bpy.context.scene, "cdmw_bridge", None)
        if mode not in RIG_DISPLAY_MODES or state is None:
            raise CommandError(f"rig_display is one of {', '.join(RIG_DISPLAY_MODES)}.")
        state.rig_display = mode
        answer["rig_display"] = state.rig_display
    if not answer:
        raise CommandError("Say what to show or hide: original, clipping or rig_display.")
    return answer


def restore(_session, arguments: Mapping[str, Any]) -> dict[str, Any]:
    row = _row(arguments)
    with blender_io.paused_editing():
        count = originals.revert(row.objects(extras=False))
    if not count:
        raise CommandError("This piece came from an older version and has no original to go back to.")
    pieces.note_changed(None)
    undo = blender_io.push_undo(f"Go Back to Original: {row.label}")
    return {"piece": row.key, "name": row.label, "meshes": count, "undo_step": undo}


_HANDLERS: dict[str, Callable[[Any, Mapping[str, Any]], dict[str, Any]]] = {
    "report": report, "fit": fit, "add": add, "show": show, "restore": restore,
}
__all__ = ["CommandError", "run"]
