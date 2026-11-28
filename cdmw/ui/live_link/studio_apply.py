"""Apply a promoted Live Edit record (``cdmw_live_link_promotion_v1``) in CDMW's studios.

Every applier runs on the UI thread and goes through the studio's own controls and edit
APIs, the same ones its buttons and its AI tools use, so each change is undoable where the
studio has undo and shows in the studio as if the user had made it:

- **Create New Item** (:func:`apply_to_new_item`): starts from the item's key as the template,
  then puts the placement (offset, rotation, scale) into Model & Placement, baked into every
  pose as Live Edit's "bake committed values" export does, and the effect (stem, offset,
  rotation, scale) into the effect workspace.
- **Motion & Combat** (:func:`apply_to_placement`): selects the item, routes the drawn
  side to the draw destination socket and carries the stowed side to the stow destination
  (the Carry box, with its own plan), and adds the placement offset to the item's child socket
  for that pose in one undo step. Scale has no socket field there; Create New Item takes it.
- **Moves & Speed** (:func:`apply_speed`): opens the action chart set and fills the set
  factor and the clip factors, as Live Edit's speed page had them.
- **Mesh Editor** (:class:`MeshPromotionApplier`): sends the transparency modes CDMW has a
  shader for (Translucent -> Equipment glass, Veil -> Sheer net veil, Clear glass -> Layered
  glass) and the glow as the editor's own undoable replacement commands, one at a time.

Each returns what it applied and what it could not, in plain sentences.
"""

from __future__ import annotations

import math
from typing import Callable

from PySide6.QtCore import QObject, QTimer

from cdmw.domain.live_link.promotion import PromotionRecord, carry_socket

#: Live Edit's PartTransparency (part_controls.hpp) -> the CDMW shader family that does the same.
TRANSPARENCY_NAMES = ("Inherit", "Opaque", "Cutout", "EyeCover", "Translucent", "TextureCutout", "Ghost", "Veil",
                      "ClearGlass")
TRANSPARENCY_SHADERS = {4: "SkinnedMeshTranslucent", 7: "SkinnedMeshTransparency", 8: "SkinnedMeshGlass"}


def _tool(window, key: str):
    """A studio's widget, built if its lazy tab was not yet."""

    from cdmw.ui.shell.lazy_tool_tab import LazyToolTab

    from cdmw.ui.speed_prefabs.hosting import hidden_tool_widget

    widget = getattr(window, "_tool_widgets_by_key", {}).get(key)
    if widget is None:
        widget = hidden_tool_widget(window, key)
    if isinstance(widget, LazyToolTab):
        return widget.ensure_widget()
    return widget


def _activate(window, key: str) -> None:
    activate = getattr(window, "_activate_tool_key", None)
    if callable(activate):
        activate(key)


# --- Create New Item -------------------------------------------------------------------------

class _NewItemApply(QObject):
    """Applies once the studio has the item's template (the template read is asynchronous)."""

    #: Waiting appliers (not parented: a closed studio must not take a pending delete with it).
    waiting: set["_NewItemApply"] = set()

    def __init__(self, workflow, record: PromotionRecord, done: Callable[[list[str]], None]) -> None:
        super().__init__()
        self._workflow, self._record, self._done = workflow, record, done
        self._controller = workflow.controller
        for other in tuple(_NewItemApply.waiting):  # A newer apply replaces one still waiting.
            other._drop()
        self._controller.template_changed.connect(self._template_ready)
        failed = getattr(self._controller, "template_failed", None)
        if failed is not None:
            failed.connect(self._template_failed)
        _NewItemApply.waiting.add(self)

    def _drop(self) -> None:
        _NewItemApply.waiting.discard(self)
        for signal, slot in ((self._controller.template_changed, self._template_ready),
                             (getattr(self._controller, "template_failed", None), self._template_failed)):
            if signal is None:
                continue
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass

    def _template_failed(self, message: str = "") -> None:
        # The record is not applied to a template the user picks later by hand.
        if self in _NewItemApply.waiting:
            self._drop()
            self._done([f"Create New Item could not read template {self._record.item.get('item_key')}: {message}"])

    def _template_ready(self, *_args) -> None:
        if self not in _NewItemApply.waiting:
            return
        if getattr(self._controller.draft, "template_key", None) != int(self._record.item["item_key"]):
            return
        self._drop()
        self._done(apply_new_item_values(self._controller, self._record))


def apply_new_item_values(controller, record: PromotionRecord) -> list[str]:
    """Placement and effect into a Create New Item draft whose template is the record's item."""

    from cdmw.ui.new_item.model_import import ModelPlacement
    from cdmw.ui.new_item.state import EffectWorkspaceState

    lines: list[str] = []
    placement = record.sections.get("placement")
    if placement and any(key in placement for key in ("position", "degrees", "scale")):
        scale = float(placement.get("scale", 1.0))
        controller.set_model_placement(ModelPlacement(offset=tuple(placement.get("position", (0.0, 0.0, 0.0))),
                                                      rotation=tuple(placement.get("degrees", (0.0, 0.0, 0.0))),
                                                      scale=(scale, scale, scale)))
        lines.append("Placement: Model & Placement now has Live Edit's offset, rotation and scale (baked into every pose).")
    effect = record.sections.get("effect")
    if effect and effect.get("stem"):
        state = EffectWorkspaceState(stem=str(effect["stem"]), scale=float(effect.get("scale", 1.0)),
                                     offset=tuple(effect.get("position", (0.0, 0.0, 0.0))),
                                     rotation=tuple(effect.get("degrees", (0.0, 0.0, 0.0))))
        controller.commit_effect_workspace(state)
        lines.append(f"Effect: {effect['stem']} with Live Edit's offset, rotation and scale.")
    elif effect:
        lines.append("Effect: not applied; the record has no effect stem.")
    if record.sections.get("carry"):
        lines.append("Carry: Create New Item has no socket choice; apply the record in Motion & Combat.")
    if record.sections.get("speed"):
        lines.append("Move speed: apply the record in Moves & Speed.")
    return lines or ["Nothing in the record applies to Create New Item."]


def apply_to_new_item(window, record: PromotionRecord, done: Callable[[list[str]], None]) -> str:
    """Start Create New Item from the record's item and apply its values once the template is read."""

    key = str(record.item.get("item_key", ""))
    if not key.isdigit():
        return "The record names no item key, so Create New Item cannot start from it."
    _activate(window, "new_item_studio")
    tab = _tool(window, "new_item_studio")
    workflow = getattr(tab, "workflow", tab)
    controller = getattr(workflow, "controller", None)
    if controller is None:
        return "Create New Item is not available in this window."
    if getattr(controller.draft, "template_key", None) == int(key) and getattr(controller, "snapshot", None) is not None:
        done(apply_new_item_values(controller, record))
        return "Applied in Create New Item."
    _NewItemApply(workflow, record, done)
    tab.prefill_template(int(key))
    return f"Create New Item is reading template {key}; the live edits follow once it is ready."


# --- Motion & Combat ------------------------------------------------------------------

def _select_text(box, text: str) -> bool:
    wanted = str(text or "").casefold()
    for index in range(box.count()):
        if box.itemText(index).casefold() == wanted or str(box.itemData(index) or "").casefold() == wanted:
            box.setCurrentIndex(index)
            return True
    return False


def _select_weapon(box, record: PromotionRecord) -> bool:
    """The record's item in the weapon box: by model path, then by its stem, then by name."""

    from pathlib import PurePosixPath

    path = str(record.item.get("archive_path", "")).replace("\\", "/").strip("/").casefold()
    stem = PurePosixPath(path).stem if path else ""
    tests = []
    if path:
        tests.append(lambda data, _text: str(getattr(data, "mesh_path", "") or "").replace("\\", "/").strip("/").casefold() == path)
    if stem:
        tests.append(lambda data, _text: str(getattr(data, "weapon_id", "") or "").casefold() == stem)
    name = str(record.item.get("name", "")).casefold()
    if name:
        tests.append(lambda _data, text: text.casefold() == name)
    for test in tests:
        for index in range(box.count()):
            data = box.itemData(index)
            if data is not None and test(data, box.itemText(index)):
                box.setCurrentIndex(index)
                return True
    return False


def placement_delta(socket, position, degrees):
    """The child socket after Live Edit's placement offset: rotated, then moved, in the socket's frame."""

    from tools.placement_studio.model import Quat, Vec3

    delta = Quat.from_euler_degrees(float(degrees[0]), float(degrees[1]), float(degrees[2]))
    rotation = socket.rotation.then(delta).normalized()
    translation = Vec3(socket.translation.x + float(position[0]), socket.translation.y + float(position[1]),
                       socket.translation.z + float(position[2]))
    return rotation, translation


def apply_to_placement(window, record: PromotionRecord) -> list[str]:
    """Sockets and the placement offset of the record's item in Motion & Combat."""

    _activate(window, "placement_studio")
    tab = _tool(window, "placement_studio")
    studio = getattr(tab, "_studio", None)
    if studio is None or getattr(studio, "_session", None) is None or getattr(studio, "_edits", None) is None:
        return ["Motion & Combat is still preparing. Apply the record again once it shows the character."]
    name = str(record.item.get("name", ""))
    if not _select_weapon(studio._weapon_box, record):
        return [f"Motion & Combat lists no weapon for {record.item.get('archive_path') or name!r}; "
                "select it there, then apply again."]
    if not studio._part_box.count():
        return ["The item has no part Motion & Combat can place."]
    if not getattr(studio, "_selected_part", ""):
        studio._part_box.setCurrentIndex(0)
    lines: list[str] = []
    carry = record.sections.get("carry") or {}
    draw = carry_socket(carry.get("draw_destination"))
    stow = carry_socket(carry.get("stow_destination"))
    if draw:
        if _select_text(studio._mesh_role_box, "held"):
            studio._route_selected_part_to(draw)
            lines.append(f"Drawn: {studio._selected_part} now held at {draw}.")
    if stow:
        if _select_text(studio._carry_box, stow):
            plan = getattr(studio, "_carry_plan", None)
            if plan is not None and not plan.blocked and plan.changes_anything:
                apply_op = getattr(studio, "_apply_move_operation", None)
                replacements = getattr(getattr(plan, "request", None), "replacements", ())
                if callable(apply_op) and not replacements:
                    apply_op(plan, None, acknowledge=lambda _box: None)
                    refresh_plan = getattr(studio, "_refresh_carry_plan", None)
                    if callable(refresh_plan):
                        refresh_plan()
                else:
                    studio._on_carry_move_clicked()
                lines.append(f"Stowed: {studio._selected_part} now carried at {stow}.")
            else:
                label = getattr(studio, "_carry_plan_label", None)
                lines.append(f"Stowed: not moved to {stow}: {label.text() if label is not None else 'nothing to change'}")
        else:
            lines.append(f"Stowed: the Carry list offers no {stow} for this item.")
    placement = record.sections.get("placement")
    if placement and ("position" in placement or "degrees" in placement):
        held = int(placement.get("profile", 1)) == 0
        binding = next((b for b in studio._session.bindings() if b.part_name == studio._selected_part), None)
        child = (binding.part.out_child_socket if held else binding.part.in_child_socket) if binding else ""
        path = studio._socket_file_of(child) if child else ""
        socket = studio._edits.socket(path, child) if path else None
        if socket is None:
            lines.append("Placement: the item has no child socket for that pose, so the offset was not applied.")
        else:
            # Live Edit's offset is relative to the game's socket: apply it to the socket as it was before the
            # first apply in this session, so applying the record again does not add it twice.
            baselines = getattr(studio, "_live_link_socket_baselines", None)
            if baselines is None:
                baselines = {}
                setattr(studio, "_live_link_socket_baselines", baselines)
            cache_key = (id(studio._edits), getattr(studio._session, "model", ""), path, child)
            base = baselines.setdefault(cache_key, socket)
            rotation, translation = placement_delta(base, placement.get("position", (0, 0, 0)),
                                                    placement.get("degrees", (0, 0, 0)))
            with studio._edits.undo_step():
                studio._edits.set_rotation_quaternion(path, child, rotation)
                studio._edits.set_translation(path, child, translation)
            studio._after_edit()
            lines.append(f"Placement: {child} ({'drawn' if held else 'sheathed'}) takes Live Edit's offset.")
        if not math.isclose(float(placement.get("scale", 1.0)), 1.0, abs_tol=1e-4):
            lines.append("Placement: scale has no socket field; apply the record in Create New Item for it.")
    if record.sections.get("speed"):
        lines.append("Move speed: apply the record in Moves & Speed.")
    return lines or ["Nothing in the record applies to Motion & Combat."]


# --- Moves & Speed -------------------------------------------------------------------------

def _shows_set(workspace, path: str) -> bool:
    chart = getattr(workspace, "_chart", None)
    return chart is not None and str(chart.path).replace("\\", "/").casefold() == path.replace("\\", "/").casefold()


class _SpeedApply(QObject):
    """Waits until Moves & Speed has read its sets and shows the record's set, then fills the factors.

    The set list is read in the background and the chosen set opens when it lands (showing a set
    resets its factors to the set's own), so the factors go in only after that, never before.
    """

    waiting: set["_SpeedApply"] = set()

    def __init__(self, workspace, path: str, factors, done: Callable[[list[str]], None], *,
                 interval_ms: int = 100, timeout_ms: int = 60000) -> None:
        super().__init__()
        self._workspace, self._path, self._factors, self._done = workspace, path, factors, done
        self._remaining_ms = timeout_ms
        self._timer = QTimer(self)
        self._timer.setInterval(interval_ms)
        self._timer.timeout.connect(self._check)
        for other in tuple(_SpeedApply.waiting):  # A newer apply replaces one still waiting.
            other._stop()
        _SpeedApply.waiting.add(self)
        self._timer.start()

    def _stop(self) -> None:
        self._timer.stop()
        _SpeedApply.waiting.discard(self)

    def _check(self) -> None:
        self._remaining_ms -= self._timer.interval()
        try:
            loading = bool(getattr(self._workspace, "loading", False))
            ready = not loading and _shows_set(self._workspace, self._path)
            if ready:
                self._stop()
                self._workspace.apply_factors(self._factors, False)
                self._done([f"Move speed: {self._path} with set factor {self._factors.set} and "
                            f"{len(self._factors.moves)} clip factors."])
            elif not loading and getattr(self._workspace, "_pending_set", "") == "" and not _shows_set(self._workspace, self._path):
                self._stop()
                self._done([f"Move speed: Moves & Speed lists no set {self._path}; nothing was changed."])
            elif self._remaining_ms <= 0:
                self._stop()
                self._done(["Move speed: Moves & Speed did not finish reading its sets; nothing was changed."])
        except RuntimeError:  # The tab was closed.
            self._stop()


def apply_speed(window, record: PromotionRecord, done: Callable[[list[str]], None] | None = None) -> list[str]:
    from cdmw.services.animation_speed_service import SpeedFactors

    speed = record.sections.get("speed")
    if not speed or not speed.get("path"):
        return ["The record has no move speeds."]
    _activate(window, "speed_prefabs")
    workspace = _tool(window, "speed_prefabs")
    if workspace is None:
        return ["Moves & Speed is not available in this window."]
    path = str(speed["path"])
    if not workspace.open_set(path):
        return [f"Moves & Speed lists no set {path}."]
    factors = SpeedFactors(set=float(speed.get("rate_factor", 1.0)), moves=dict(speed.get("factors") or {}))
    if not getattr(workspace, "loading", False) and _shows_set(workspace, path):
        workspace.apply_factors(factors, False)
        return [f"Move speed: {path} with set factor {factors.set} and {len(factors.moves)} clip factors."]
    _SpeedApply(workspace, path, factors, done or (lambda _lines: None))
    return [f"Move speed: Moves & Speed is reading its sets; {path} gets Live Edit's factors once it is shown."]


# --- Mesh Editor -----------------------------------------------------------------------------

#: Live Edit's glow multiplier (1 = the item's own glow) on CDMW's 0-20 glow strength, whose default is 4.
#: A guess at the same brightness, not measured in game.
GLOW_STRENGTH_PER_MULTIPLIER = 4.0


def mesh_commands(record: PromotionRecord, parts: list[dict], *, shader_part_ids=None) -> tuple[list[tuple[str, dict]], list[str]]:
    """The Mesh Editor replacement commands for the record, by part index, and what has no equivalent.

    Parts are matched by index (Live Edit's material regions follow the model's part order).
    ``shader_part_ids`` are the parts the shader-control panel offers; others are left alone.
    The lines say what is *sent*: the editor shows each change in its own undo history, or refuses it.
    """

    from cdmw.domain.mesh.emission import EmissionChoice

    commands: list[tuple[str, dict]] = []
    lines: list[str] = []
    ids = [str(part.get("id", "")) for part in parts]
    offered = set(ids) if shader_part_ids is None else set(shader_part_ids)
    for index, mode in enumerate((record.sections.get("transparency") or {}).get("modes") or ()):
        if not mode or mode == 1:
            continue
        if index >= len(ids):
            lines.append(f"Transparency: part {index + 1} is not in this Mesh Editor document.")
            continue
        shader = TRANSPARENCY_SHADERS.get(int(mode))
        name = TRANSPARENCY_NAMES[int(mode)] if 0 <= int(mode) < len(TRANSPARENCY_NAMES) else str(mode)
        if shader is None:
            lines.append(f"Transparency: {name} on part {index + 1} has no CDMW shader; it stays Live Edit only.")
            continue
        if ids[index] not in offered:
            lines.append(f"Transparency: part {index + 1} takes no shader controls in the Mesh Editor; left as it is.")
            continue
        commands.append(("replacement_shader_controls", {"part_ids": [ids[index]],
                                                          "shader_controls": {"shader": shader, "values": {}}}))
        lines.append(f"Transparency: {name} for part {index + 1} ({parts[index].get('name', '')}) sent.")
    material = record.sections.get("material") or {}
    if material.get("emissive_enabled") and material.get("emissive_color_override") and ids:
        tint = tuple(min(1.0, max(0.0, float(value))) for value in material.get("emissive_tint", (1.0, 1.0, 1.0)))
        strength = min(20.0, max(0.0, float(material.get("emissive_multiplier", 1.0)) * GLOW_STRENGTH_PER_MULTIPLIER))
        commands.append(("replacement_emission", {"part_ids": ids,
                                                  "emission": EmissionChoice(color=tint, intensity=strength).to_dict()}))
        lines.append(f"Glow: {tint} at strength {strength:g} for every part sent (the strength is an estimate).")
    if any(key in material for key in ("smoothness", "metallic")):
        lines.append("Surface: smoothness and metallic are set at import in the Mesh Editor; they stay Live Edit only.")
    return commands, lines


#: Running appliers. Not parented to the tab: a document closed mid-apply must not take a
#: pending delete with it; a finished applier is dropped here and goes on the UI thread.
_RUNNING: set["MeshPromotionApplier"] = set()


class MeshPromotionApplier(QObject):
    """Sends the record's commands to the Mesh Editor one at a time, as its panels do."""

    def __init__(self, tab, commands: list[tuple[str, dict]], done: Callable[[list[str]], None], *,
                 interval_ms: int = 100, timeout_ms: int = 60000) -> None:
        super().__init__()
        _RUNNING.add(self)
        self._tab, self._commands, self._done = tab, list(commands), done
        self._sent: list[str] = []
        self._remaining_ms = timeout_ms
        self._timer = QTimer(self)
        self._timer.setInterval(interval_ms)
        self._timer.timeout.connect(self._next)
        self._timer.start()
        self._next()

    def _next(self) -> None:
        from cdmw.automation.authoring_commands import _editor_busy, _send

        if not self._commands:
            self._finish()
            return
        self._remaining_ms -= self._timer.interval()
        if self._remaining_ms <= 0:
            self._sent.append("The Mesh Editor stayed busy; the rest of the record was not sent.")
            self._commands.clear()
            self._finish()
            return
        try:
            if _editor_busy(self._tab):
                return
            command, arguments = self._commands.pop(0)
            if not _send(self._tab, command, arguments):
                self._sent.append(f"The Mesh Editor did not take {command}.")
        except RuntimeError:  # The document was closed.
            self._sent.append("The Mesh Editor document closed; the rest of the record was not sent.")
            self._commands.clear()
            self._finish()

    def _finish(self) -> None:
        if self not in _RUNNING:
            return
        self._timer.stop()
        _RUNNING.discard(self)
        self._done(self._sent)


def apply_to_mesh(window, record: PromotionRecord, done: Callable[[list[str]], None]) -> list[str]:
    from cdmw.automation.authoring_commands import _shown_editor
    from cdmw.services.mesh_rust_replacement import replacement_ui_state

    tab = _shown_editor(window)
    if tab is None:
        return ["Open the item in the Mesh Editor first (Pick from Game opens it)."]
    target = tab._current_target_entry() if hasattr(tab, "_current_target_entry") else None
    wanted = str(record.item.get("archive_path", "")).replace("\\", "/").strip("/").casefold()
    if wanted and target is not None and str(target.path).replace("\\", "/").strip("/").casefold() != wanted:
        return [f"The Mesh Editor shows {target.path}, not {record.item.get('archive_path')}. Open the record's item first."]
    if not getattr(tab, "standalone_rust_host_panel_commands_supported", False):
        return ["This Mesh Editor helper does not take panel commands from CDMW."]
    session = getattr(tab, "standalone_rust_authoring_session", None)
    state = replacement_ui_state(session) if session is not None else {"available": False, "reason": "No editing session."}
    if not state.get("available"):
        return [f"The Mesh Editor cannot change materials here: {state.get('reason', '')}"]
    shader_ids = None
    try:
        from cdmw.services.mesh_shader_controls import shader_controls_ui_state

        shader_ui = shader_controls_ui_state(session, state)
        shader_ids = {str(part.get("id", "")) for part in shader_ui.get("parts", ())} if shader_ui.get("available") else set()
    except Exception:  # The panel's own check runs again when the command arrives.
        shader_ids = None
    commands, lines = mesh_commands(record, list(state.get("parts", ())), shader_part_ids=shader_ids)
    if not commands:
        return lines or ["Nothing in the record applies to the Mesh Editor."]
    MeshPromotionApplier(tab, commands, lambda problems: done(
        lines + problems + ["Each change is in the Mesh Editor's undo history; one it refused says why there."]))
    return [f"Sending {len(commands)} change(s) to the Mesh Editor..."]


def cancel_pending_applies() -> None:
    """Stop any waiting Live Link studio apply timers/watchers during shutdown."""
    for item in tuple(_NewItemApply.waiting):
        item._drop()
    for item in tuple(_SpeedApply.waiting):
        item._stop()
    for item in tuple(_RUNNING):
        item._commands.clear()
        item._timer.stop()
        _RUNNING.discard(item)


__all__ = ["MeshPromotionApplier", "TRANSPARENCY_SHADERS", "apply_new_item_values", "apply_speed", "apply_to_mesh",
           "apply_to_new_item", "apply_to_placement", "cancel_pending_applies", "mesh_commands", "placement_delta"]
