"""The list of pieces in the scene, and the checks that keep it up to date by themselves.

`tick()` runs from Blender's timer. It is the only place that writes to the list the panel
shows, because Blender does not allow that while a panel is being drawn.
"""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Any, Iterable, Mapping

import bpy

from . import blender_io, session
from .core import checks
from .core.names import friendly_name, slot_name
from .i18n import tr

#: Seconds without a change before a piece is checked.
AUTO_CHECK_DELAY = 0.8
#: A piece that takes longer than this is only checked when the artist asks.
SLOW_CHECK_SECONDS = 1.0
#: Catches changes Blender does not announce, such as a renamed or hidden mesh.
LIST_REFRESH_SECONDS = 2.0


@dataclass
class Row:
    link_id: str
    key: str
    #: What the session calls this piece when it is checked or sent.
    target: str
    label: str
    kind: str
    source_path: str = ""
    #: Names under which the change tracking knows this piece.
    tracked: frozenset[str] = frozenset()
    parts: tuple[str, ...] = ()
    extras: tuple[str, ...] = ()
    hidden: bool = False
    #: Of several meshes in this row, the ones a send would take.
    chosen: tuple[str, ...] = ()

    @property
    def id(self) -> str:
        return f"{self.link_id}|{self.key}"

    @property
    def session(self):
        return session.get_session(self.link_id)

    def objects(self, *, extras: bool = True) -> list:
        names = (*self.parts, *self.extras) if extras else self.parts
        found = (bpy.data.objects.get(name) for name in names)
        return [obj for obj in found if obj is not None]


@dataclass
class _State:
    rows: list[Row] = field(default_factory=list)
    stale: bool = True
    refreshed_at: float = 0.0
    changed_at: float = 0.0
    selection: tuple = ()
    following: bool = False


_state = _State()


def reset() -> None:
    global _state
    _state = _State()


def rows() -> list[Row]:
    return _state.rows


def note_changed(names: Iterable[str] | None) -> None:
    """Objects changed (or, with None, anything may have): check again once the artist pauses."""

    _state.changed_at = time.monotonic()
    _state.stale = True
    if names is None:
        return
    touched = set(names)
    for row in _state.rows:
        owner = row.session
        if owner is None or touched.isdisjoint(row.extras if row.kind == "game" else row.parts):
            continue
        owner.unchecked.add(row.key)


# -- what is in the scene -------------------------------------------------------------

def _is_hidden(objects: list) -> bool:
    return bool(objects) and all(obj.hide_viewport or obj.hide_get() for obj in objects)


def _game_rows(current) -> list[Row]:
    hub = current.link_kind == "hub"
    groups: dict[str, list] = {}
    for obj in blender_io.tagged_parts(current.link_id):
        aid = str(obj.get("cdmw_asset_id") or "")
        groups.setdefault(aid if hub else str(obj.get("cdmw_piece") or aid), []).append(obj)
    order = {key: number for number, key in enumerate(current.pulled_assets)}
    found = []
    for key in sorted(groups, key=lambda name: order.get(name, len(order))):
        parts = groups[key]
        info = current.pulled_assets.get(key, {})
        source = str(info.get("source_path") or parts[0].get("cdmw_source_path") or "")
        label = str(info.get("display_name") or parts[0].get("cdmw_display_name") or "")
        if not label:
            label = friendly_name(source or str(info.get("stem") or parts[0].get("cdmw_node_name") or key), tr)
        extras = current._associated_extras(parts)
        found.append(Row(
            current.link_id, key, key if hub else "__auto__", label, "game", source,
            frozenset(str(o.get("cdmw_piece") or o.get("cdmw_asset_id") or "") for o in parts),
            tuple(o.name for o in parts), tuple(o.name for o in extras), _is_hidden(parts),
        ))
    return _tell_apart(found)


def _tell_apart(rows: list[Row]) -> list[Row]:
    """One item can bring several models; those start with what each of them is."""

    names = Counter(row.label for row in rows)
    return [replace(row, label=f"{slot_name(row.source_path, tr)} ({row.label})")
            if names[row.label] > 1 and slot_name(row.source_path, tr) else row for row in rows]


def _animation_row(current) -> Row | None:
    meta = current.active_animation or (current.package if current.package.get("kind") == "animation" else None)
    if not meta:
        return None
    objects = blender_io.tagged_animation_objects(current.link_id)
    if not objects:
        return None
    key = str(meta.get("asset_id") or "animation")
    label = str(meta.get("clip_name") or meta.get("source") or tr("Animation"))
    return Row(current.link_id, key, key if current.link_kind == "hub" else "__auto__", label, "animation",
               str(meta.get("source_path") or ""), parts=tuple(o.name for o in objects), hidden=_is_hidden(objects))


def _model_row(current, taken: set[str]) -> Row | None:
    models = [obj for obj in bpy.data.objects
              if obj.type == "MESH" and obj.name not in taken and not obj.get("cdmw_reference")
              and "cdmw_part_index" not in obj.keys() and obj.name in bpy.context.view_layer.objects
              and not blender_io.is_startup_cube(obj)]
    if not models:
        return None
    # Like Blender's own exporters: with some of them selected, only those are sent.
    chosen = [obj for obj in models if obj.select_get()] or models
    if len(chosen) < len(models):
        label = tr("Your own meshes ({chosen} of {count} selected)", chosen=len(chosen), count=len(models))
    else:
        label = models[0].name if len(models) == 1 else tr("Your own meshes ({count})", count=len(models))
    return Row(current.link_id, session.MODEL_TARGET, session.MODEL_TARGET, label, "model",
               parts=tuple(o.name for o in models), hidden=_is_hidden(models),
               chosen=tuple(o.name for o in chosen))


def _collect() -> list[Row]:
    found: list[Row] = []
    owner = None
    for current in session.active_sessions():
        if current.closed:
            continue
        found.extend(_game_rows(current))
        clip = _animation_row(current)
        if clip is not None:
            found.append(clip)
        if owner is None or current.link_kind == "hub":
            owner = current
    if owner is not None:
        taken = {name for row in found for name in (*row.parts, *row.extras)}
        mine = _model_row(owner, taken)
        if mine is not None:
            found.append(mine)
    return found


# -- the list Blender draws --------------------------------------------------------------

def list_state():
    return getattr(getattr(bpy.context, "window_manager", None), "cdmw_pieces", None)


def selected() -> Row | None:
    state = list_state()
    if state is None or not 0 <= state.index < len(state.rows):
        return None
    wanted = state.rows[state.index].piece_id
    return next((row for row in _state.rows if row.id == wanted), None)


def report_for(row: Row) -> dict[str, Any]:
    owner = row.session
    return dict(owner.reports.get(row.key) or {}) if owner is not None else {}


def _issues(findings: Iterable[Mapping[str, Any]]) -> list:
    return [f for f in findings if f.get("severity") != checks.INFO]


def describe(row: Row) -> tuple[str, int]:
    """The state shown behind a piece, and how many things need fixing before it can be sent."""

    report = report_for(row)
    owner = row.session
    waiting = owner is not None and bool(owner.unchecked & {row.key, *row.tracked})
    blocked = sum(1 for f in report.get("issues", ()) if f.get("severity") == checks.BLOCK)
    if waiting and report.get("slow"):
        return "unchecked", 0
    if blocked:
        return "blocked", blocked
    if row.kind == "model":
        return "edited", 0
    if report.get("edited"):
        return "edited", 0
    return "clean", 0


def _publish() -> bool:
    """Copy the rows into the Blender collection, but only what differs."""

    state = list_state()
    if state is None:
        return False
    wanted = []
    for row in _state.rows:
        status, count = describe(row)
        wanted.append((row.id, row.label, row.kind, status, count, row.hidden))
    now = [(r.piece_id, r.label, r.kind, r.state, r.issues, r.hidden) for r in state.rows]
    if wanted == now:
        return False
    chosen = state.rows[state.index].piece_id if 0 <= state.index < len(state.rows) else ""
    known = {entry[0] for entry in now}
    empty = not now
    if [entry[0] for entry in wanted] != [entry[0] for entry in now]:
        state.rows.clear()
        for _entry in wanted:
            state.rows.add()
    for item, entry in zip(state.rows, wanted):
        item.piece_id, item.label, item.kind, item.state, item.issues, item.hidden = entry
    ids = [entry[0] for entry in wanted]
    fresh = [number for number, piece in enumerate(ids) if piece not in known]
    if fresh and not empty:
        index = fresh[0]
    else:
        index = ids.index(chosen) if chosen in ids else min(max(state.index, 0), max(len(ids) - 1, 0))
    _set_index(state, index)
    return True


def _set_index(state, index: int) -> None:
    _state.following = True
    try:
        if state.index != index:
            state.index = index
    finally:
        _state.following = False


def refresh(*, force: bool = False) -> bool:
    now = time.monotonic()
    if not force and not _state.stale and now - _state.refreshed_at < LIST_REFRESH_SECONDS:
        return False
    before = {row.id: (row.parts, row.extras, row.chosen) for row in _state.rows}
    _state.rows = _collect()
    _state.stale = False
    _state.refreshed_at = now
    for row in _state.rows:
        # A part that was added, removed or deleted changes what would be sent.
        if row.id in before and before[row.id] != (row.parts, row.extras, row.chosen) and row.session is not None:
            row.session.unchecked.add(row.key)
        elif row.id not in before and (row.extras or row.kind == "model") and row.session is not None:
            row.session.unchecked.add(row.key)
        elif row.kind == "game" and _painted(row.objects()) != bool(report_for(row).get("painted")):
            # Blender says nothing when a texture is painted, so this is looked up now and then.
            row.session.unchecked.add(row.key)
    return _publish()


# -- the list follows the selection, and the other way round ---------------------------------

def _selection() -> tuple:
    context = bpy.context
    active = getattr(getattr(getattr(context, "view_layer", None), "objects", None), "active", None)
    names = tuple(sorted(obj.name for obj in getattr(context, "selected_objects", ()) or ()))
    return (active.name if active is not None else "", names)


def follow_selection() -> bool:
    now = _selection()
    if now == _state.selection:
        return False
    _state.selection = now
    if any(row.chosen for row in _state.rows):
        _state.stale = True
    state = list_state()
    if state is None:
        return False
    owners = {name: row.id for row in _state.rows for name in (*row.parts, *row.extras)}
    for obj in session.selection_targets(bpy.context):
        piece = owners.get(obj.name)
        if piece is None:
            continue
        index = next((n for n, item in enumerate(state.rows) if item.piece_id == piece), state.index)
        if index == state.index:
            return False
        _set_index(state, index)
        return True
    return False


def on_index_changed(_self, _context) -> None:
    """A click in the list selects that piece in the viewport."""

    if _state.following:
        return
    row = selected()
    if row is not None:
        select(row)


def select(row: Row) -> bool:
    if getattr(bpy.context, "mode", "OBJECT") != "OBJECT":
        return False
    layer = bpy.context.view_layer
    chosen = [obj for obj in row.objects() if obj.name in layer.objects and not obj.hide_get()]
    if not chosen:
        return False
    for obj in layer.objects:
        if obj.select_get() != (obj in chosen):
            obj.select_set(obj in chosen)
    layer.objects.active = chosen[0]
    _state.selection = _selection()
    return True


def target(context) -> tuple[Any, str]:
    """The link and piece that Send, Build Mod and Game File work on."""

    row = selected()
    if row is not None and row.session is not None:
        return row.session, row.target
    from . import ui

    return ui._active_target_session(context, ui._edit(), ui._hub()), "__auto__"


# -- checks -----------------------------------------------------------------------------

def _painted(objects: list) -> bool:
    from . import material_factors, textures

    for obj in objects:
        for role, image, material in textures.iter_role_images(obj):
            if role == material_factors.ROLE:
                if material_factors.current(material, image) != material_factors.synced(material):
                    return True
            elif bool(getattr(image, "is_dirty", False)):
                return True
    return False


def check(row: Row) -> dict[str, Any]:
    """Look at one piece now and remember what was found."""

    owner = row.session
    if owner is None:
        return {}
    started = time.perf_counter()
    objects = row.objects()
    painted = row.kind == "game" and _painted(objects)
    edited = row.kind == "model" or painted
    if row.kind == "game" and not edited:
        edited = bool(owner.dirty_assets(pieces=set(row.tracked), include_textures=False))
    found = owner.detect_export_context(row.target, inspect_mesh=False)
    if edited or found.get("is_kitbash"):
        edited = True
        found = owner.detect_export_context(row.target, hash_textures=False)
    remember(row, found, edited=edited)
    owner.unchecked.difference_update({row.key, *row.tracked})
    if row.kind == "game" and not edited:
        owner.touched.difference_update(row.tracked)
    report = owner.reports[row.key]
    report["painted"] = painted
    report["seconds"] = time.perf_counter() - started
    report["slow"] = report["seconds"] > SLOW_CHECK_SECONDS
    return report


def remember(row: Row, found: Mapping[str, Any], *, edited: bool = True) -> None:
    """Keep what a check or a refused send said, and show it on the piece it is about."""

    owner = row.session
    if owner is None:
        return
    siblings = [other for other in _state.rows if other.link_id == row.link_id and other.kind == row.kind]
    findings = _issues(found.get("issues") if found.get("issues") is not None else found.get("findings", ()))
    if row.target == "__auto__" and len(siblings) > 1:
        # A worn set is checked as a whole. Each piece shows the lines about its own meshes.
        names = {name for obj in row.objects() for name in (obj.name, str(obj.get("cdmw_node_name") or ""))}
        findings = [f for f in findings if f.get("part") in names or not f.get("part")]
    before = owner.reports.get(row.key) or {}
    owner.reports[row.key] = {**found, "issues": findings, "edited": edited,
                              "slow": bool(before.get("slow")), "painted": bool(before.get("painted"))}


def remember_for(current, target_id: str, summary: Mapping[str, Any]) -> None:
    """Show the findings of a refused send or export on the pieces they are about."""

    if not _state.rows:
        refresh(force=True)
    for row in _state.rows:
        if row.link_id == current.link_id and target_id in ("", "__auto__", row.target, row.key):
            if target_id in ("", "__auto__") and row.target != "__auto__" and row != selected():
                continue
            remember(row, {**report_for(row), "issues": list(summary.get("findings", ()))})
    _publish()


def _next_to_check() -> Row | None:
    chosen = selected()
    order = ([chosen] if chosen is not None else []) + [row for row in _state.rows if row != chosen]
    for row in order:
        owner = row.session
        if owner is None or not owner.unchecked & {row.key, *row.tracked}:
            continue
        if not (owner.reports.get(row.key) or {}).get("slow"):
            return row
    return None


def _can_check() -> bool:
    context = bpy.context
    if time.monotonic() - _state.changed_at < AUTO_CHECK_DELAY or getattr(context, "mode", "OBJECT") != "OBJECT":
        return False
    screen = getattr(context, "screen", None)
    if screen is not None and getattr(screen, "is_animation_playing", False):
        return False
    return not any(s.pull_pending or s._loading_package for s in session.active_sessions())


def tick() -> bool:
    """Bring the list, its marks and its selection up to date. At most one piece is checked per call."""

    if list_state() is None:
        return False
    changed = refresh()
    changed = follow_selection() or changed
    if _can_check():
        row = _next_to_check()
        if row is not None:
            check(row)
            changed = _publish() or changed
    if changed:
        session._tag_redraw()
    return changed


__all__ = ["AUTO_CHECK_DELAY", "Row", "check", "describe", "follow_selection", "list_state", "note_changed",
           "on_index_changed", "refresh", "remember", "remember_for", "report_for", "reset", "rows", "select",
           "selected", "target", "tick"]
