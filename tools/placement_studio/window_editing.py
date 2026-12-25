"""The edit panel and every mutating action behind it.

Split from `window.py` to stay under the owner file-size ceiling. The division is by role: this
module *changes* the plan (nudge, rotate, roll, revert, undo, export, package), while `window.py`
builds the shell and *shows* the result.

Two conventions worth keeping in mind when editing here:

* Socket translation and rotation are stored in **parent-bone space**, so a world-space axis
  from the viewport must be converted before it is applied.
* Rotation is composed as quaternions and only ever *displayed* as euler degrees — the child
  sockets sit at pitch 90, where euler deltas silently read zero.
"""

from __future__ import annotations

from dataclasses import replace
from typing import List, Sequence

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QLabel,
    QMessageBox,
    QPushButton,
)

from cdmw.domain.part_names import same_part_name
from cdmw.ui.button_icons import icon_button

from .clip_names import socket_label
from .editing import NUDGE_STEPS, EditError
from .glossary import AIM_LABEL, tip
from .report_style import inspector_html
from .new_socket import NewSocketDialog, keyboard_hint
from .skeleton import world_to_bone
from .model import SWORD_ROW, Vec3


#: Kept for callers that import it from here; Save as mod's owner is `save_mod.MOD_MANAGERS`.
from .save_mod import MOD_MANAGERS as PACKAGE_MANAGERS  # noqa: E402,F401


class EditPanelMixin:
    """The edit controls and the actions they drive. Mixed into `PlacementStudioWindow`."""

    def _build_edit_controls(self) -> None:
        """Create the editing controls. The Position and Advanced tabs lay them out.

        These used to sit in a three-row strip under the viewport, every one of them disabled
        until a socket had been found in a tree of bone names. They are grouped by task now,
        and the window selects the item's own attach point for them (`_auto_select_attach_point`).
        """

        from .window import fit_popup  # local: `window` imports this module

        # The drag modes. The two that create or re-route are offered on the Advanced tab;
        # the combo is the one record of which mode is live.
        self._mode_box = QComboBox()
        for label, value, hint in (
            ("Look around", "off", "Drag to orbit. Nothing is edited in this mode."),
            ("Move", "move", "Drag the selected point to reposition it."),
            ("Rotate", "rotate", "Drag to twist the selected point."),
            ("Tilt", "tilt", "Drag to roll the item along its own length."),
            ("Send to socket", "route",
             "Click a socket in the viewport to hang the selected item there."),
            ("New attach point", "pick",
             "Click anywhere on the body to create a socket at that spot."),
        ):
            self._mode_box.addItem(label, value)
            self._mode_box.setItemData(
                self._mode_box.count() - 1, hint, Qt.ToolTipRole
            )
        self._mode_box.currentIndexChanged.connect(self._on_mode_changed)

        self._angle_box = QComboBox()
        for degrees in (1.0, 5.0, 15.0, 45.0):
            self._angle_box.addItem(f"{degrees:.0f}°", degrees)
        self._angle_box.setToolTip(
            "How far each Turn button turns it, and each step of a Rotate or Tilt drag.")
        self._angle_box.setCurrentIndex(1)  # 5° — fine enough to aim, coarse enough to feel
        self._angle_box.currentIndexChanged.connect(
            lambda _i: self._viewport.set_angle_snap(float(self._angle_box.currentData() or 5.0))
        )

        self._step_box = QComboBox()
        for label, value, risky in NUDGE_STEPS:
            # The guide flags 0.100 as a risky jump; say so rather than offering it plainly.
            centimetres = value * 100
            # Two whole labels rather than an English suffix, which no catalogue can translate.
            label = f"{centimetres:g} cm  (large)" if risky else f"{centimetres:g} cm"
            self._step_box.addItem(label, value)
        self._step_box.setToolTip(
            "How far each Move button and each drag step moves it. 2 cm is a normal "
            "adjustment; 10 cm is large enough to push an item through the body."
        )
        fit_popup(self._step_box)
        self._step_box.setCurrentIndex(1)  # 0.020 — the guide's "normal nudge"
        self._step_box.currentIndexChanged.connect(
            lambda _i: self._viewport.set_snap(self._snap_step())
        )

        self._edit_target = QLabel("Nothing selected")
        self._edit_target.setObjectName("SectionTitle")
        self._edit_target.setWordWrap(True)

        # Socket translation is in *parent-bone* space, so these axes follow the bone's
        # orientation, not the world. Saying so prevents "-X should move it left" confusion.
        self._nudge_buttons: List[QPushButton] = []
        for axis, index in (("X", 0), ("Y", 1), ("Z", 2)):
            for sign, glyph in ((-1.0, "−"), (1.0, "+")):
                button = QPushButton(f"{axis} {glyph}")
                button.setToolTip(
                    "Move one step. The directions follow the bone this point is attached to, "
                    "not the screen, so watch the view to see which way it goes."
                )
                button.setFixedWidth(32)
                button.clicked.connect(
                    lambda _checked=False, i=index, s=sign: self._nudge_axis(i, s)
                )
                self._nudge_buttons.append(button)

        # Rotation is authored in degrees; the guide forbids hand-editing quaternions.
        self._euler: List[QDoubleSpinBox] = []
        for name in ("roll", "pitch", "yaw"):
            box = QDoubleSpinBox()
            # Shown in (-180, 180], but an arrow may step past either end: a point turned a
            # half turn, as most back points are, otherwise had a dead arrow in one direction.
            box.setRange(-360.0, 360.0)
            box.setSingleStep(1.0)
            box.setDecimals(1)
            box.setPrefix(f"{name} ")
            box.setSuffix("°")
            box.setToolTip(
                "The exact angle, in degrees. Type a value and press Enter, or drag in the view "
                "with Rotate or Tilt to aim it by eye."
            )
            # Wide enough for the longest thing it can hold, measured rather than guessed.
            box.setFixedWidth(box.fontMetrics().horizontalAdvance(f"{name} -360.0°") + 34)
            # Applied as the value changes: arrows and the wheel used to change the number
            # without turning anything, and the next refresh put the old number back. Typing
            # still waits for Enter, or every keystroke would be an edit.
            box.setKeyboardTracking(False)
            box.valueChanged.connect(lambda _value: self._apply_euler())
            self._euler.append(box)

        # The exact offset, in the same directions as the Move buttons. Each box writes only
        # its own axis, so the others keep the file's full precision.
        self._position: List[QDoubleSpinBox] = []
        for index, name in enumerate(("X", "Y", "Z")):
            box = QDoubleSpinBox()
            box.setRange(-500.0, 500.0)
            box.setSingleStep(0.5)
            box.setDecimals(1)
            box.setPrefix(f"{name} ")
            box.setSuffix(" cm")
            box.setToolTip(
                "The exact offset in centimetres, along the same directions as the Move "
                "buttons. Type a value and press Enter, or use the arrows or the mouse wheel."
            )
            box.setFixedWidth(box.fontMetrics().horizontalAdvance(f"{name} -500.0 cm") + 34)
            box.setKeyboardTracking(False)
            box.valueChanged.connect(lambda _value, i=index: self._apply_position(i))
            self._position.append(box)

        # Turns that follow the view, so "left" is left on screen whatever bone or item frame
        # the point is stored in. Each turns by the Turn by angle about the point it hangs from.
        self._turn_buttons: List[QPushButton] = []
        for glyph, spoken, axis, sign, hint in (
            ("◀", "Swing left", 1, 1.0, "Swing it left or right as seen in the view."),
            ("▶", "Swing right", 1, -1.0, "Swing it left or right as seen in the view."),
            ("▲", "Tip up", 0, 1.0, "Tip it up or down as seen in the view."),
            ("▼", "Tip down", 0, -1.0, "Tip it up or down as seen in the view."),
            ("↺", "Spin anticlockwise", 2, 1.0, "Spin it in the plane of the screen."),
            ("↻", "Spin clockwise", 2, -1.0, "Spin it in the plane of the screen."),
        ):
            button = QPushButton(glyph)
            button.setAccessibleName(spoken)
            button.setToolTip(hint)
            button.setFixedWidth(28)
            button.clicked.connect(
                lambda _checked=False, a=axis, s=sign: self._turn_in_view(a, s))
            self._turn_buttons.append(button)

        self._revert_button = QPushButton("Reset this point")
        self._revert_button.setToolTip(
            "Put the selected attach point back where the game has it. Other points are left "
            "alone."
        )
        self._revert_button.clicked.connect(self._revert_socket)

        self._new_socket_button = QPushButton("New attach point…")
        self._new_socket_button.setToolTip(tip("Attach point", keyboard_hint()))
        self._new_socket_button.clicked.connect(lambda: self._create_socket())

        # The step that makes a *newly created* child socket actually do something. Routing the
        # body socket moves where an item sits; the child socket is what aims it, and a socket
        # the user just invented has no vanilla pairing for the tool to infer.
        self._use_orientation_button = QPushButton(AIM_LABEL)
        self._use_orientation_button.setToolTip(
            "Aim the selected item using the selected point.\n\n"
            "Use this when an item hangs at a strange angle after being moved — it means the "
            "game had no matching angle defined for its new spot."
        )
        self._use_orientation_button.clicked.connect(self._use_selected_as_orientation)

        # The correction the tool used to apply behind the user's back. A half turn about Y is
        # exactly what separates the hip child socket from the back one on every weapon in the
        # corpus, so it is usually right — but the check that decided *whether* to apply it is
        # a geometry heuristic, and it was wrong often enough to ship an inverted sword. It
        # reports now, and this applies the turn when the user agrees.
        self._turn_over_button = QPushButton("Flip 180°")
        self._turn_over_button.setAccessibleName("Turn it the right way up")
        self._turn_over_button.setToolTip(
            "Turn the item over: a half turn about its attach point.\n\n"
            "Use it when an item hangs upside down or back to front. Only offered for an "
            "attach point that aims this one item."
        )
        self._turn_over_button.clicked.connect(self._turn_selected_socket_over)

        self._undo_button = icon_button("undo", "Undo")
        self._undo_button.setShortcut("Ctrl+Z")
        self._undo_button.setToolTip("Undo the last change (Ctrl+Z).")
        self._undo_button.clicked.connect(self._undo)
        self._redo_button = icon_button("redo", "Redo")
        self._redo_button.setShortcut("Ctrl+Y")
        self._redo_button.setToolTip("Redo the change you undid (Ctrl+Y).")
        self._redo_button.clicked.connect(self._redo)
        self._export_button = QPushButton("Export files…")
        self._export_button.setToolTip(
            "Write the changed game files to a folder, without making a mod. For checking "
            "the files or building a mod by hand; to use the changes in game, Save as mod."
        )
        self._export_button.clicked.connect(self._export)

        self._viewport.socket_dragged.connect(self._on_socket_dragged)
        self._viewport.socket_rotated.connect(self._on_socket_rotated)
        self._viewport.weapon_clicked.connect(self._on_weapon_clicked)
        self._viewport.socket_rolled.connect(self._on_socket_rolled)
        self._viewport.set_snap(0.020)
        self._viewport.set_angle_snap(5.0)

    # ── edit actions ────────────────────────────────────────────────

    def _nudge_axis(self, axis: int, sign: float) -> None:
        step = self._snap_step() * sign
        deltas = [0.0, 0.0, 0.0]
        deltas[axis] = step
        self._nudge(*deltas)

    def _nudge(self, dx: float, dy: float, dz: float, *, dragging: bool = False) -> None:
        if self._edits is None or not self._selected_socket:
            return
        path = self._socket_file_of(self._selected_socket)
        if not path:
            self.statusBar().showMessage(f"No file defines {self._selected_socket}")
            return
        try:
            self._edits.nudge(path, self._selected_socket, dx, dy, dz)
        except EditError as exc:
            self.statusBar().showMessage(str(exc))
            return
        self._after_drag_edit() if dragging else self._after_edit()

    def _on_socket_dragged(self, socket_name: str, dx: float, dy: float, dz: float) -> None:
        """A move drag: the view sends a world-space delta along the camera plane.

        The translation it changes is in the parent bone's space, or for the item's own point
        the item's, so it is converted first; applied as it came, the point did not follow
        the pointer once its bone was turned away from the world axes.
        """

        if socket_name != self._selected_socket:
            self._select_socket(socket_name)
        delta = Vec3(dx, dy, dz)
        if self._session is not None:
            delta = self._session.world_delta_for_socket(
                self._selected_socket, delta,
                attached_to=self._attached_body_socket(self._selected_socket),
            )
        self._nudge(delta.x, delta.y, delta.z, dragging=True)

    def _attached_body_socket(self, socket_name: str) -> str:
        """The body spot an item's own point is mated with, for the way it is shown.

        Empty for a body spot, and for a point nothing hangs from. The selected slot and the
        Show it setting win, so a point used both in hand and put away turns in the frame
        that is on screen.
        """

        session = self._session
        if session is None or not socket_name or session.placed(socket_name) is not None:
            return ""
        held = (self._mesh_role_box.currentData() or "held") == "held"
        bindings = list(session.bindings())
        current = self._current_binding()
        if current is not None:
            bindings.insert(0, current)
        for binding in bindings:
            part = binding.part
            pairs = [(part.in_child_socket, part.in_socket), (part.out_child_socket, part.out_socket)]
            if held:
                pairs.reverse()
            for child, body in pairs:
                if child == socket_name and body and session.placed(body) is not None:
                    return body
        return ""

    def _turn_in_view(self, axis_index: int, sign: float) -> None:
        """One Turn button: turn by the Turn by angle about a view direction."""

        if not self._selected_socket:
            return
        axis = self._viewport.view_axes()[axis_index]
        degrees = sign * float(self._angle_box.currentData() or 5.0)
        self._turn_socket(self._selected_socket, axis.x, axis.y, axis.z, degrees)

    def _apply_position(self, index: int) -> None:
        """One Position box: set that axis of the offset, keeping the other two exact."""

        if self._edits is None or not self._selected_socket:
            return
        path = self._socket_file_of(self._selected_socket)
        current = self._edits.socket(path, self._selected_socket) if path else None
        if current is None:
            return
        values = [current.translation.x, current.translation.y, current.translation.z]
        wanted = self._position[index].value() / 100.0
        if abs(values[index] - wanted) < 5e-5:
            return  # the box only rounded what the file holds
        values[index] = wanted
        try:
            self._edits.set_translation(path, self._selected_socket, Vec3(*values))
        except EditError as exc:
            self.statusBar().showMessage(str(exc))
            return
        self._after_edit()

    def _bindable_chart_sockets(self, socket_name: str):
        """Chart sockets this new socket could stand in for.

        A `.paac` reference may only be swapped for a name of the *same length*, so the set
        of charts a new socket can serve is decided the moment it is named. Reporting it here
        turns "why is my socket ignored by the draw" into something visible.
        """

        from .animation_sets import AnimationSetIndex

        if self._edits is None or len(socket_name) == 0:
            return []
        index = AnimationSetIndex.from_files(
            {path: self._edits.chart_bytes(path) or b"" for path in self._edits.charts()}
        )
        out = []
        for chart_socket in index.sockets():
            if chart_socket == socket_name or len(chart_socket) != len(socket_name):
                continue
            clips = index.clips_for_socket(chart_socket)
            draws = [c for c in clips if "weapon_out" in c or "weapon_in" in c]
            out.append((chart_socket, len(clips), len(draws)))
        out.sort(key=lambda row: -row[2])
        return out

    def _offer_animation_binding(self, socket_name: str) -> None:
        """After creating an attach point, offer to point the draw/sheathe charts at it."""

        candidates = self._bindable_chart_sockets(socket_name)
        usable = [row for row in candidates if row[2] > 0] or candidates
        if not usable:
            self.statusBar().showMessage(
                f"Created {socket_name}. No chart socket shares its {len(socket_name)}-character "
                f"length, so no animation can be retargeted to it yet."
            )
            return
        chart_socket, clips, draws = usable[0]
        answer = QMessageBox.question(
            self,
            "Use this attach point for the animations?",
            f"{socket_name} is the same length as {chart_socket}, which {clips} clip(s) run "
            f"through — {draws} of them draw or sheathe.\n\n"
            f"Retarget those charts from {chart_socket} to {socket_name}?\n\n"
            f"This is the same-length swap the manual workflow uses, and it lands as a "
            f"pending change you can review before exporting.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            self.statusBar().showMessage(
                f"Created {socket_name} — bind it later from the Animation tab"
            )
            return
        self._retarget_between(chart_socket, socket_name)

    def _retarget_between(self, old_name: str, new_name: str) -> None:
        """Swap one chart socket for another across every chart that names it."""

        if self._edits is None:
            return
        if getattr(self, '_background_loading', False) and not self._ensure_chart_indexes():
            self.statusBar().showMessage("Loading...")
            return
        index = self._chart_index()
        model = self._session.model if self._session else ""
        applied = 0
        for chart in index.charts_referencing(old_name, model=model):
            try:
                self._edits.retarget(chart.game_path, old_name, new_name)
                applied += 1
            except EditError as exc:
                self.statusBar().showMessage(str(exc))
                return
        self._after_edit()
        self.statusBar().showMessage(
            f"{new_name} now drives {applied} chart(s) that used {old_name}"
        )

    def _nearest_bone(self, point):
        """The bone a picked point should hang off — the closest one in world space."""

        session = self._session
        if session is None or session.hierarchy is None:
            return None
        best = None
        best_distance = None
        for bone in session.hierarchy:
            if not any(bone.bind_matrix):
                continue
            distance = bone.world_position.distance_to(point)
            if best_distance is None or distance < best_distance:
                best_distance = distance
                best = bone
        return best

    def _on_surface_picked(self, x: float, y: float, z: float) -> None:
        """A click in pick mode: open the dialog already aimed at that spot."""

        point = Vec3(float(x), float(y), float(z))
        bone = self._nearest_bone(point)
        if bone is None:
            self.statusBar().showMessage("No bone to attach that point to")
            return
        self.statusBar().showMessage(
            f"Picked a point on {bone.name} — naming the attach point"
        )
        self._create_socket(picked=point)
        # One pick per arming: leaving the mode live means the next orbit drag creates
        # another socket.
        position = self._mode_box.findData("off")
        if position >= 0:
            self._mode_box.setCurrentIndex(position)

    def _on_mode_changed(self, _index: int) -> None:
        mode = str(self._mode_box.currentData() or "off")
        self._viewport.set_edit_mode(mode)
        # Both step boxes stay live in every mode: the Move and Turn buttons use them too.
        sync = getattr(self, "_sync_mode_buttons", None)
        if sync is not None:
            sync(mode)
        if mode == "route":
            self.statusBar().showMessage(self._route_hint())
        elif mode == "pick":
            self.statusBar().showMessage(
                "Click the body where the attach point should sit — it will be parented to "
                "the nearest bone. Needs Meshes on."
            )
            self._ensure_meshes_visible()

    # ── new attach point (Tier A2) ──────────────────────────────────

    def _socket_files(self):
        """The socket files a new socket may be defined in, labelled for the dialog.

        Body sockets and item child sockets live in different files and mean different things —
        a body socket is a place on the character, a child socket is a frame on the item — so the
        choice is explicit rather than inferred.
        """

        session = self._session
        if session is None:
            return []
        files = []
        seen = set()
        for placed in session.placed_sockets():
            path = placed.socket.source_file
            if path and path not in seen:
                seen.add(path)
                files.append((f"{session.label} body sockets  ({path.rsplit('/', 1)[-1]})", path))
        weapon = session.weapon
        if weapon is not None and weapon.game_path not in seen:
            files.append(
                (f"{weapon.weapon_id} child sockets  (on the item)", weapon.game_path)
            )
        return files

    def _retarget_length_target(self):
        """The name length that would let the selected chart socket be retargeted.

        Surfaced because it is otherwise invisible: the Animation tab simply offers no candidates
        for `Spine2_B_SubWeapon_Socket`, and nothing tells the user that 25 characters is the way
        out of that.
        """

        chart_socket = str(getattr(self, "_chart_socket_box", None) and
                           self._chart_socket_box.currentData() or "")
        if not chart_socket or self._edits is None:
            return 0, ""
        from .animation import retarget_candidates

        if retarget_candidates(chart_socket, defined_sockets=self._edits.defined_sockets()):
            return 0, ""  # already retargetable; no need to steer the name
        return len(chart_socket), (
            f"No defined socket matches the {len(chart_socket)} characters of "
            f"{chart_socket!r}, so the draw animation cannot be retargeted yet. A socket of "
            "exactly that length unblocks it."
        )

    def _create_socket(self, picked=None) -> None:
        dialog = self._new_socket_dialog(picked)
        if dialog is not None and dialog.exec() == QDialog.Accepted:
            self._add_new_socket(dialog.game_path, dialog.socket())

    def _new_socket_dialog(self, picked=None):
        session = self._session
        if session is None or self._edits is None:
            return

        files = self._socket_files()
        if not files:
            self.statusBar().showMessage("No socket file to define a socket in")
            return

        # A picked point arrives in world space; a socket is stored relative to its parent
        # bone, so it has to be taken into that bone's frame or it lands at the origin.
        start_translation = None
        parent_hint = ""
        picked_hint = ""
        if picked is not None and session.hierarchy is not None:
            bone = self._nearest_bone(picked)
            if bone is not None:
                parent_hint = bone.name
                start_translation = world_to_bone(picked, bone)
                picked_hint = (
                    f"picked on {bone.name}, "
                    f"{start_translation.distance_to(Vec3()):.3f} m from the bone"
                )

        sockets_by_file: dict = {}
        for _label, path in files:
            document_sockets = {}
            for placed in session.placed_sockets():
                if placed.socket.source_file == path:
                    document_sockets[placed.name] = placed.socket
            weapon = session.weapon
            if weapon is not None and weapon.game_path == path:
                document_sockets = dict(weapon.sockets)
            sockets_by_file[path] = document_sockets

        preferred = self._socket_file_of(self._selected_socket) if self._selected_socket else ""
        if picked is not None and files:
            preferred = files[0][1]
        length, reason = self._retarget_length_target()
        return NewSocketDialog(
            self,
            files=files,
            sockets_by_file=sockets_by_file,
            bones=[bone.name for bone in session.hierarchy] if session.hierarchy else [],
            preferred_file=preferred,
            copy_from=self._selected_socket,
            target_length=length,
            target_length_reason=reason,
            start_translation=start_translation,
            preferred_parent=parent_hint,
            picked_hint=picked_hint,
        )

    def _add_new_socket(self, game_path, socket) -> None:
        try:
            self._edits.add_socket(game_path, socket)
        except EditError as exc:
            QMessageBox.warning(self, "Could not create the socket", str(exc))
            return

        self._after_edit()
        self._populate_parts()
        # Select it so the very next thing the user does — nudge, rotate, route — lands on it.
        self._select_socket(socket.name)
        self._offer_animation_binding(socket.name)
        where = "on the item" if socket.parent_bone == "" else f"on {socket.parent_bone}"
        self.statusBar().showMessage(
            f"Created {socket.name} {where} — route a part to it, or retarget an animation to it"
        )

    def _use_selected_as_orientation(self) -> None:
        """Route the selected part's child socket to the selected socket, for the current role."""

        session = self._session
        if session is None or self._edits is None:
            return
        weapon = session.weapon
        target = self._selected_socket
        if weapon is None or target not in weapon.sockets:
            self.statusBar().showMessage(
                "Select a child socket on the item first — that is what carries orientation"
            )
            return
        binding = next(
            (b for b in session.bindings() if b.part_name == self._selected_part), None
        )
        if binding is None or not binding.part.source_file:
            self.statusBar().showMessage("Select a part to give an orientation to")
            return

        role = self._mesh_role_box.currentData() or "stowed"
        held = role == "held"
        field = "out_child_socket" if held else "in_child_socket"
        previous = (
            binding.part.out_child_socket if held else binding.part.in_child_socket
        ) or "(none)"
        if previous == target:
            self.statusBar().showMessage(f"{binding.part_name} already uses {target} when {role}")
            return
        try:
            self._edits.set_route(binding.part.source_file, binding.part_name, field, target)
        except EditError as exc:
            self.statusBar().showMessage(str(exc))
            return
        self._after_edit()
        self._populate_parts()
        self.statusBar().showMessage(
            f"{binding.part_name} ({role}) now aimed by {target} (was {previous})"
        )

    def _route_hint(self) -> str:
        part = self._selected_part or "(no part selected)"
        role = self._mesh_role_box.currentData() or "stowed"
        return f"Route mode: click a socket to carry {part} when {role}"

    def _on_socket_clicked(self, socket_name: str) -> None:
        """A viewport socket click means *select*, except in route mode, where it means *use*."""

        if str(self._mode_box.currentData() or "off") == "route":
            self._route_selected_part_to(socket_name)
            return
        self._select_socket(socket_name)

    def _route_selected_part_to(self, socket_name: str) -> None:
        """Point the selected part's socket for the current role at the clicked socket.

        This is the hip-to-back edit, and it is Tier B: only the descriptor's routing attribute
        changes, so no socket definition and no geometry is touched. `set_route` refuses a socket
        nothing defines, which is the failure that used to produce a mod that crashed on load.
        """

        session = self._session
        if session is None or self._edits is None:
            return
        part_name = self._selected_part
        if not part_name:
            self.statusBar().showMessage("Select a part first — then click a socket to route it")
            return
        binding = next((b for b in session.bindings() if b.part_name == part_name), None)
        if binding is None or not binding.part.source_file:
            self.statusBar().showMessage(f"No descriptor row to re-route for {part_name}")
            return

        role = self._mesh_role_box.currentData() or "stowed"
        field = "in_socket" if role == "stowed" else "out_socket"
        previous = getattr(binding.part, field, "") or "(none)"
        if previous == socket_name:
            self.statusBar().showMessage(f"{part_name} already uses {socket_name} when {role}")
            return
        try:
            self._edits.set_route(binding.part.source_file, part_name, field, socket_name)
        except EditError as exc:
            self.statusBar().showMessage(str(exc))
            return
        note = self._follow_child_socket(binding, socket_name, role)
        self._after_edit()
        # Re-label the dropdown so the new route is visible where the target was chosen.
        self._populate_parts()
        if role == "stowed":
            note += self._orientation_diagnostic(socket_name)
            note += self._warn_if_angle_is_wrong(socket_name)
        self.statusBar().showMessage(
            f"Routed {part_name} ({role}): {previous} -> {socket_name}{note}"
        )

    def _follow_child_socket(self, binding, socket_name: str, role: str) -> str:
        """Move the child socket to match the new body socket, when the item defines one.

        The two are a pair in every vanilla row, and the child socket is what holds the item's
        *orientation* — so routing the body socket alone leaves a back-slung sword hanging at the
        hip's angle. Where the item has no matching child socket (a one-hand sword has no back
        one) the orientation is inherited and the user is told to fix it with Rotate or Tilt,
        rather than the tool silently routing to something undefined.
        """

        session = self._session
        if session is None or self._edits is None:
            return ""
        held = role == "held"
        wanted = session.conventional_child_socket(socket_name, held=held)
        if not wanted and not held:
            # The live bindings resolve against the selected weapon, so the pairing this move
            # needs may simply not be among them.
            from . import carry as _carry

            wanted = _carry.FALLBACK_CHILD_SOCKETS.get(socket_name, "")
        part = binding.part
        current = part.out_child_socket if held else part.in_child_socket
        if not wanted or wanted == current:
            return ""

        weapon = session.weapon
        if weapon is None:
            return ""
        note = ""
        if wanted not in weapon.sockets:
            note = self._borrow_child_socket(weapon, wanted, current)
            if not note:
                return (
                    f"  —  orientation still from {current or '(none)'}: this item has no "
                    f"{wanted} and no other item defines one, so use Rotate or Tilt to aim it"
                )
        field = "out_child_socket" if held else "in_child_socket"
        try:
            self._edits.set_route(part.source_file, part.part_name, field, wanted)
        except EditError:
            # A child socket the item lists but no loaded file defines: keep the body route,
            # which is valid on its own, and leave the orientation for the user to adjust.
            return f"  —  orientation still from {current or '(none)'}"
        return f"  (orientation {current or '(none)'} -> {wanted}){note}"

    def _inversion_diagnostic(self, socket_name: str):
        """Measure whether the stowed item sticks upward out of its attachment point.

        A stowed weapon hangs *down* from where it is fixed — off the hip, or down the back
        from the shoulder — so the far end of the mesh should sit below the socket. Measured on
        the placed geometry, which is the only thing that cannot disagree with what is on
        screen, and returned as evidence rather than acted on.
        """

        from .orientation import InversionDiagnostic, diagnose_inversion

        session = self._session
        if session is None:
            return InversionDiagnostic()
        placed = {p.name: p.world_position for p in session.placed_sockets()}
        mesh = getattr(self._viewport, "_weapon", None)
        return diagnose_inversion(
            placed.get(socket_name), list(getattr(mesh, "vertices", ()) or ())
        )

    def _orientation_diagnostic(self, socket_name: str) -> str:
        """Report on the item's aim at a destination. Never changes it.

        This used to add a half turn about Y on its own when the geometry read inverted. The
        turn is often the right one — it is exactly what separates the hip child socket
        (identity) from the back one (0, 1, 0, 0) on every weapon in the corpus — but the
        *check* is a heuristic: mesh origins, geometry distribution, attachment transforms and
        child-socket composition all differ by asset, so it could write an inverted orientation
        while the preview and the naming convention both said otherwise.

        So it warns, and `Turn it the right way up` under the aim controls applies the turn
        when the user agrees with it.
        """

        from . import carry as _carry
        from .orientation import INVERSION_MESSAGE

        session = self._session
        if session is None or self._edits is None:
            return ""
        if _carry.zone_of(socket_name) not in ("hip", "back"):
            return ""
        refresh = getattr(self, "_refresh_meshes", None)
        if refresh is None:
            return ""  # no viewport: nothing placed to measure
        refresh()
        diagnostic = self._inversion_diagnostic(socket_name)
        if not diagnostic.inverted:
            return ""
        return f"  —  {INVERSION_MESSAGE} Use {AIM_LABEL} or Flip 180°."

    def _turn_selected_socket_over(self) -> None:
        """Add a half turn about Y to the selected child socket, because the user asked.

        The same correction the old automatic check applied, now behind an explicit control
        with the diagnostic beside it. A shared socket is refused: the correction would move
        every other row aimed by it, which is the failure clone-on-write exists to prevent.
        """

        from .orientation import half_turn_about_y

        session, edits = self._session, self._edits
        socket_name = self._selected_socket
        if session is None or edits is None or not socket_name:
            return
        weapon = session.weapon
        if weapon is None or socket_name not in weapon.sockets:
            self.statusBar().showMessage(
                "Select the item's own child socket — that is what holds its angle."
            )
            return
        users = self._point_users(socket_name)
        if len(users) > 1:
            self.statusBar().showMessage(
                f"{socket_name} aims {len(users)} rows ({', '.join(users)}), so turning it "
                f"here would move all of them. Move the item with Move it instead, "
                f"which gives it a point of its own."
            )
            return
        turned = half_turn_about_y(weapon.sockets[socket_name].rotation)
        try:
            edits.set_rotation_quaternion(weapon.game_path, socket_name, turned)
        except EditError as exc:
            self.statusBar().showMessage(str(exc))
            return
        self._after_edit()
        self._refresh_meshes()
        self.statusBar().showMessage(f"Turned {socket_name} a half turn about Y")

    def _warn_if_angle_is_wrong(self, socket_name: str) -> str:
        """Say so when an item is left aimed for a different part of the body.

        Silence here is what produced a sword hanging upside down on the back: the child
        socket still said `Pelvis_L_ChildSocket`, which is an identity rotation, while the
        back needs a half turn. The check is cheap and the name carries the answer, so there
        is no reason for the tool to leave it to the eye.
        """

        from . import carry as _carry

        session = self._session
        binding = next(
            (b for b in (session.bindings() if session else [])
             if b.part_name == self._selected_part),
            None,
        )
        if binding is None:
            return ""
        child = binding.part.in_child_socket or ""
        want_zone = _carry.zone_of(socket_name)
        # The child socket is named for the body socket it belongs with, so its zone is
        # readable the same way.
        have_zone = _carry.zone_of(child.replace("ChildSocket", "Socket"))
        if not child or not want_zone or not have_zone or want_zone == have_zone:
            return ""
        return (
            f"  —  WARNING: it is still aimed by {child}, which belongs to the "
            f"{_carry.ZONE_LABELS.get(have_zone, have_zone).lower()}, so it will hang at the "
            f"wrong angle. Select the socket you want and press {AIM_LABEL}."
        )

    def _borrow_child_socket(self, weapon, wanted: str, current: str) -> str:
        """Give the item the child socket it lacks, using vanilla's angle for that spot.

        A one-hand sword defines only hip child sockets, because the game never slings it on
        the back. Routing it there left it on the hip's identity rotation, and the back socket
        is a 180-degree turn about Y — which is precisely why the blade came out upside down.

        The angle is copied from whichever item does define that child socket. That is safe
        because every weapon shares one local axis convention: all of them, one-hand and
        two-hand alike, put `Basic_ChildSocket` at the same translation and rotation. The
        translation is *not* copied — it is the grip offset along the blade, and a two-hand
        sword's -0.470 would slide a shorter weapon far off its own handle, so the item keeps
        the offset it already had.
        """

        session = self._session
        game_path = getattr(weapon, "game_path", "")
        lookup = getattr(session, "borrowed_child_socket", None)
        if session is None or self._edits is None or not game_path or lookup is None:
            return ""
        source = lookup(wanted)
        if source is None:
            return ""
        # Keep the offset the item was already hanging by, not its grip: `Basic_ChildSocket`
        # is where the hand holds it, which is a different point along the blade from where it
        # rests against the body.
        existing = weapon.sockets.get(current)
        borrowed = replace(
            source,
            name=wanted,
            source_file=game_path,
            translation=existing.translation if existing is not None else source.translation,
        )
        try:
            self._edits.add_socket(game_path, borrowed)
        except EditError:
            return ""
        return f", angle borrowed from vanilla's {wanted}"

    def _on_weapon_clicked(self) -> None:
        """Clicking the item selects the socket that positions it, for the current role.

        The *child* socket is chosen, not the body socket: it is per-item, so editing it cannot
        disturb the other parts routed through the same body socket (RHand_Socket carries 42).
        """

        session = self._session
        if session is None:
            return
        binding = next(
            (b for b in session.bindings() if b.part_name == (self._selected_part or "")), None
        )
        if binding is None:
            binding = next(
                (b for b in session.bindings() if same_part_name(b.part_name, SWORD_ROW)), None
            )
        if binding is None:
            return
        role = self._mesh_role_box.currentData() or "stowed"
        if binding.part_name == self._selected_part:
            # The point Fine-tune picks: the item's own unless several slots share it, where a
            # change could never be saved, or Adjust says otherwise.
            self._auto_select_attach_point(force=True)
            if self._selected_socket:
                self.statusBar().showMessage(
                    f"Selected {self._selected_socket} — the {role} offset for "
                    f"{binding.part_name}"
                )
                return
        child = (
            binding.part.in_child_socket if role == "stowed" else binding.part.out_child_socket
        )
        target = child or (
            binding.part.in_socket if role == "stowed" else binding.part.out_socket
        )
        if not target:
            return
        self._select_socket(target)
        self.statusBar().showMessage(
            f"Selected {target} — the {role} offset for {binding.part_name}"
        )

    def _on_socket_rolled(self, socket_name: str, degrees: float) -> None:
        """Tilt: roll the item about its own long axis, in the item's *local* space.

        Passing the world blade axis through the bone-space conversion looked right and was not:
        the child socket is composed as its inverse, so the rotation lands in a different frame
        and the blade drifted off its own direction. Rotating about the local long axis is a
        true roll — measured drift 0.18 degrees, which is float noise.
        """

        if self._edits is None or self._session is None:
            return
        if socket_name != self._selected_socket:
            self._select_socket(socket_name)
        path = self._socket_file_of(self._selected_socket)
        axis = self._local_blade_axis
        if not path or axis is None:
            self.statusBar().showMessage("Select a weapon to roll along its blade")
            return
        try:
            self._edits.rotate_by(path, self._selected_socket, axis, degrees)
        except EditError as exc:
            self.statusBar().showMessage(str(exc))
            return
        self._after_drag_edit()

    def _on_socket_rotated(
        self, socket_name: str, ax: float, ay: float, az: float, degrees: float
    ) -> None:
        """A Rotate drag in the view: the light refresh until the drag ends."""

        self._turn_socket(socket_name, ax, ay, az, degrees, dragging=True)

    def _turn_socket(
        self, socket_name: str, ax: float, ay: float, az: float, degrees: float, *,
        dragging: bool = False,
    ) -> None:
        """Apply a twist. The axis arrives in world space and must be converted."""

        if self._edits is None or self._session is None:
            return
        if socket_name != self._selected_socket:
            self._select_socket(socket_name)
        path = self._socket_file_of(self._selected_socket)
        if not path:
            self.statusBar().showMessage(f"No file defines {self._selected_socket}")
            return
        # A socket's rotation is stored in its parent bone's space, or for the item's own point
        # in the frame of the body spot it mates with, so a world axis would otherwise twist
        # about the wrong direction entirely.
        body = self._attached_body_socket(self._selected_socket)
        axis = self._session.world_axis_for_socket(
            self._selected_socket, Vec3(ax, ay, az), attached_to=body)
        try:
            self._edits.rotate_by(path, self._selected_socket, axis, degrees,
                                  item_side=bool(body))
        except EditError as exc:
            self.statusBar().showMessage(str(exc))
            return
        self._after_drag_edit() if dragging else self._after_edit()

    def _apply_euler(self) -> None:
        if self._edits is None or not self._selected_socket:
            return
        path = self._socket_file_of(self._selected_socket)
        if not path:
            return
        roll, pitch, yaw = (box.value() for box in self._euler)
        try:
            self._edits.set_rotation_euler(path, self._selected_socket, roll, pitch, yaw)
        except EditError as exc:
            self.statusBar().showMessage(str(exc))
            return
        self._after_edit()

    def _revert_socket(self) -> None:
        """Restore one socket to vanilla by re-applying its original values."""

        if self._edits is None or not self._selected_socket:
            return
        path = self._socket_file_of(self._selected_socket)
        state = self._edits.state(path, self._selected_socket) if path else None
        if state is None:
            return
        try:
            if state.translation_changed:
                self._edits.set_translation(path, state.name, state.original.translation)
            if state.rotation_changed:
                self._edits.set_rotation_quaternion(path, state.name, state.original.rotation)
        except EditError as exc:
            self.statusBar().showMessage(str(exc))
            return
        self._after_edit()

    def _visible_history(self):
        from .layout_util import is_current_page

        candidates: list[str] = []
        if is_current_page(self._built_attr("_constraints_page")):
            candidates.append("constraints")
        elif is_current_page(self._built_attr("_behaviour_page")):
            candidates.append("rig")
        elif is_current_page(self._built_attr("_animation_editor_page")):
            stack = list(reversed(getattr(self, "_undo_context_stack", ())))
            anim_or_combat = [area for area in stack if area in ("animation", "combat")]
            for area in ("animation", "combat"):
                if area not in anim_or_combat:
                    anim_or_combat.append(area)
            candidates.extend(anim_or_combat)
        elif is_current_page(self._built_attr("_animation_page")):
            candidates.append("combat")
        elif is_current_page(self._built_attr("_carry_page")):
            candidates.append("placement")
        for area in reversed(getattr(self, "_undo_context_stack", ())):
            if area not in candidates:
                candidates.append(area)
        if "placement" not in candidates:
            candidates.append("placement")

        for area in candidates:
            if self._history_position(area)[0] > 0:
                return area
        for area in candidates:
            if self._history_position(area) != (0, False):
                return area
        return candidates[0] if candidates else "placement"

    def _history_position(self, area):
        if area == "animation":
            return len(self._clip_edit_undo), bool(self._clip_edit_redo)
        if area == "combat":
            can_undo = bool(getattr(self, "_can_undo_combat", lambda: False)())
            can_redo = bool(getattr(self, "_can_redo_combat", lambda: False)())
            return int(can_undo), can_redo
        if area in ("constraints", "rig"):
            history = self._constraint_history if area == "constraints" else self._behaviour_history
            return len(history.undo), bool(history.redo)
        return (self._edits.command_count, self._edits.can_redo) if self._edits else (0, False)

    def _refresh_history_buttons(self):
        area = self._visible_history()
        position, can_redo = self._history_position(area)
        self._undo_button.setEnabled(bool(position))
        self._redo_button.setEnabled(can_redo)
        labels = {
            "combat": ("Undo timeline edit (Ctrl+Z)", "Redo timeline edit (Ctrl+Y)"),
            "animation": ("Undo clip edit (Ctrl+Z)", "Redo clip edit (Ctrl+Y)"),
            "constraints": ("Undo constraint edit (Ctrl+Z)", "Redo constraint edit (Ctrl+Y)"),
            "rig": ("Undo rig behaviour edit (Ctrl+Z)", "Redo rig behaviour edit (Ctrl+Y)"),
            "placement": ("Undo placement edit (Ctrl+Z)", "Redo placement edit (Ctrl+Y)"),
        }
        undo_tip, redo_tip = labels.get(area, ("Undo (Ctrl+Z)", "Redo (Ctrl+Y)"))
        self._undo_button.setToolTip(undo_tip)
        self._redo_button.setToolTip(redo_tip)

    def _step_history(self, area, *, redo):
        position, can_redo = self._history_position(area)
        if not (can_redo if redo else position):
            return
        if area == "constraints":
            self._step_constraint_history(redo=redo)
        elif area == "rig":
            self._step_behaviour_history(redo=redo)
        elif area == "combat":
            self._redo_combat_edit() if redo else self._undo_combat_edit()
        elif area == "animation":
            self._redo_clip_edit() if redo else self._undo_clip_edit()
        else:
            step = self._edits.redo if redo else self._edits.undo
            if step():
                self._after_edit()
                self._populate_parts()
        self._refresh_history_buttons()

    def _undo(self) -> None:
        self._step_history(self._visible_history(), redo=False)

    def _redo(self) -> None:
        self._step_history(self._visible_history(), redo=True)

    def _after_drag_edit(self) -> None:
        """One step of a drag in the view: only what the view and Fine-tune show.

        Every step used to run the whole of `_after_edit`, rebuilding the file changes, the
        attach point list, the action chart lists and the status for each mouse movement:
        about two thirds of a step, for panels nobody reads while dragging. Those wait for the
        drag to end (`_settle_after_drag`), or for the pointer to rest, then refresh once.
        """

        session = self._session
        updated = False
        if session is not None and self._edits is not None and self._selected_socket:
            path = self._socket_file_of(self._selected_socket)
            if path:
                sock = self._edits.socket(path, self._selected_socket)
                if sock is not None:
                    updated = session.update_socket_transform(
                        path,
                        self._selected_socket,
                        translation=sock.translation,
                        rotation=sock.rotation,
                    )
                    if updated:
                        self._bindings = session.bindings()
        if not updated:
            self._rebuild_session_from_edits()
        self._refresh_scene()
        self._refresh_edit_panel()
        self._update_gizmo_anchor()
        self._drag_settle_pending = True
        timer = getattr(self, "_drag_settle_timer", None)
        if timer is None:
            timer = self._drag_settle_timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(400)
            timer.timeout.connect(self._settle_after_drag)
        timer.start()

    def _settle_after_drag(self) -> None:
        """Bring every panel up to date with the edits a drag made, once."""

        if getattr(self, "_drag_settle_pending", False):
            self._after_edit()

    def _after_edit(self) -> None:
        """Re-resolve, re-render, and refresh every dependent pane after an edit."""

        # Whatever a drag left for later is covered by this full refresh.
        self._drag_settle_pending = False
        timer = getattr(self, "_drag_settle_timer", None)
        if timer is not None:
            timer.stop()
        self._rebuild_session_from_edits()
        self._refresh_scene()
        self._refresh_diff()
        self._refresh_edit_panel()
        self._refresh_animation()
        self._populate_tree()
        if self._selected_socket:
            self._inspector.setHtml(inspector_html(self._describe_socket(self._selected_socket)))
        # A move can give the item a new attach point; follow it unless one was picked by hand.
        self._auto_select_attach_point()
        if self._edits is not None and self._edits.command_count > 0:
            record_ctx = getattr(self, "_record_undo_context", None)
            if callable(record_ctx):
                record_ctx("placement")
        self._report_status()

    def _rebuild_session_from_edits(self) -> None:
        """Feed edited bytes back into the resolver so the view reflects pending changes."""

        session = self._session
        if session is None or self._edits is None:
            return
        rebuilt = session.with_edited_files(self._edits.current_files())
        self._session = rebuilt
        self._bindings = rebuilt.bindings()

    def _refresh_diff(self) -> None:
        from .report_style import operation_scope_html, pending_changes_html

        if self._edits is None:
            self._diff_view.setHtml(pending_changes_html([], []))
            self._refresh_mod_list()
            return
        lines = self._edits.diff()
        plan = self._edits.to_plan()
        operations = self._edits.operations()
        loose = len(self._edits.loose_commands())
        header = [
            f"{len(operations)} operation(s), {loose} free-form edit(s), "
            f"{len(plan.operations)} file operation(s), "
            f"{len(self._edits.modified_paths())} file(s)",
            f"tiers: {plan.tier_counts() or '{}'}",
            "",
        ]
        # Which operation each change belongs to, above the file list. Without it a session
        # holding three operations read as one undifferentiated set of pending changes, which
        # is the reading that made packaging all of them look reasonable.
        self._diff_view.setHtml(
            operation_scope_html(operations, loose)
            + pending_changes_html(header, lines)
        )
        self._refresh_diff_title(len(plan.operations))
        self._refresh_mod_list()

    def _refresh_diff_title(self, count: int) -> None:
        # Address the tab by its widget: a hardcoded index silently renamed the wrong tab
        # the moment Animation was inserted ahead of it. Advanced sets it when it is built.
        tabs = self._built_attr("_advanced_tabs")
        if tabs is not None and tabs.indexOf(self._diff_view) >= 0:
            self._set_advanced_page_text(self._diff_view, f"File changes ({count})")

    def _refresh_edit_panel(self) -> None:
        editable = bool(self._selected_socket) and bool(self._socket_file_of(self._selected_socket))
        for button in self._nudge_buttons:
            button.setEnabled(editable)
        for widget in (*self._euler, *self._position, *self._turn_buttons):
            widget.setEnabled(editable)
        self._revert_button.setEnabled(editable)
        self._refresh_history_buttons()
        has_changes = bool(self._edits and self._edits.modified_paths())
        self._export_button.setEnabled(has_changes)
        self._new_socket_button.setEnabled(self._session is not None and self._edits is not None)
        # Only a child socket on the item can aim it, so the control is live only for those.
        weapon = self._session.weapon if self._session is not None else None
        self._use_orientation_button.setEnabled(
            bool(self._selected_part)
            and weapon is not None
            and self._selected_socket in weapon.sockets
        )
        # A socket that aims more than one row is refused rather than turned, so the control
        # is only live where the turn would stay local to this item.
        aims_one_row = (
            weapon is not None
            and self._selected_socket in weapon.sockets
            and len(self._point_users(self._selected_socket)) <= 1
        )
        self._turn_over_button.setEnabled(bool(aims_one_row))
        refresh_carry_points = getattr(self, "_refresh_carry_point_actions", None)
        if refresh_carry_points is not None:
            refresh_carry_points()

        if not self._selected_socket:
            self._edit_target.setText("Nothing selected")
            self._edit_target.setToolTip("")
            refresh_share = getattr(self, "_refresh_share_note", None)
            if refresh_share is not None:
                refresh_share()
            return

        path = self._socket_file_of(self._selected_socket)
        state = self._edits.state(path, self._selected_socket) if (self._edits and path) else None
        # Report whichever fields actually changed. Showing only a translation delta made a
        # rotation-only edit read as "modified  Δ +0.000 +0.000 +0.000", which looks like a bug.
        suffix = ""
        if state is not None and state.modified:
            parts: List[str] = []
            if state.translation_changed:
                delta = state.translation_delta()
                parts.append(f"move Δ {delta.x:+.3f} {delta.y:+.3f} {delta.z:+.3f}")
            if state.rotation_changed:
                # Angle between quaternions, not a euler difference: at pitch +/-90 the euler
                # triples are identical for rotations 35 degrees apart, so the delta read zero.
                parts.append(
                    f"rotated {state.current.rotation.angle_to(state.original.rotation):.1f}°"
                )
            if state.parent_changed:
                parts.append(f"reparented -> {state.current.parent_bone}")
            suffix = f"  (changed: {', '.join(parts)})"
        elif not path:
            suffix = "  (no game file defines it, so it cannot be changed)"
        self._edit_target.setText(socket_label(self._selected_socket) + suffix)
        self._edit_target.setToolTip(f"{self._selected_socket}\n{path}")
        refresh_share = getattr(self, "_refresh_share_note", None)
        if refresh_share is not None:
            refresh_share()

        # A point a move created has no vanilla original, so no edit state; its live values
        # still belong in the boxes. Leaving the previous point's numbers there made the first
        # arrow click write those angles onto the new point, a half turn on a back move.
        current = state.current if state is not None else (
            self._edits.socket(path, self._selected_socket) if (self._edits and path) else None
        )
        if current is not None:
            roll, pitch, yaw = current.rotation.to_euler_degrees()
            offset = current.translation
            for box, value in (*zip(self._euler, (roll, pitch, yaw)),
                               *zip(self._position, (offset.x * 100, offset.y * 100,
                                                     offset.z * 100))):
                box.blockSignals(True)
                box.setValue(value)
                box.blockSignals(False)

    def _packaged_units(self, operation_ids: Sequence[str]) -> dict:
        """The equipment units the selected operations belong to, for the scope checks."""

        session, edits = self._session, self._edits
        if session is None or edits is None:
            return {}
        wanted = set(operation_ids)
        resolve = getattr(self, "_resolve_unit_by_id", None)
        if resolve is None:
            return {}
        units = {}
        for operation in edits.operations():
            if operation.operation_id not in wanted or not operation.equipment_unit_id:
                continue
            # By id, not by whatever weapon is selected now: the case-row and family checks are
            # made against the unit the operation was actually made for, and a resolution that
            # silently misses would skip those checks rather than fail them.
            unit, _error = resolve(operation.equipment_unit_id)
            if unit is not None and unit.unit_id == operation.equipment_unit_id:
                units[unit.unit_id] = unit
        return units

    def _shared_socket_users(self) -> dict:
        """Child socket -> the descriptor rows aimed by it, read off vanilla.

        Keyed twice. By name it counts every row naming the socket on any item, which
        over-reports: child sockets are per socket file, so the two shield rows naming
        `Spine2_B_Shield_ChildSocket` read different files and share nothing. By
        `(socket file, name)` it counts the rows that read that file
        (`PlacementSession.file_shared_users`), and the preflight uses that entry where there is
        one. A file the rules cannot place keeps every row, since under-reporting moves
        somebody else's weapon.
        """

        session = self._session
        if session is None:
            return {}
        users = {
            name: usage.child_offset
            for name, usage in session.usage_map().items()
            if usage.child_offset
        }
        users.update(session.file_shared_users())
        return users

    def _point_users(self, socket_name: str):
        """The rows a change of this point moves: per file for the item's own point."""

        session = self._session
        if session is None or not socket_name:
            return ()
        weapon = session.weapon
        if weapon is not None and socket_name in weapon.sockets:
            return session.file_socket_users(weapon, socket_name)
        return session.child_socket_users(socket_name)

    # ── over the other shoulder, hang like another item ─────────────

    def _other_shoulder_target(self):
        """`(point, child socket)` when Over the other shoulder applies, else `("", None)`.

        It applies to a body point with no left or right partner that the selected slot hangs
        from in the way the view shows it: mirroring a hip point is Mirror to the other side's
        job, and a point the slot does not use has no item to mirror.
        """

        from . import carry_plan

        session = self._session
        name = self._selected_socket
        binding = self._current_binding() if session is not None else None
        if session is None or binding is None or not name or session.placed(name) is None:
            return "", None
        if carry_plan.mirrorable(name):
            return "", None
        part = binding.part
        role = self._mesh_role_box.currentData() or "held"
        pairs = [(part.in_socket, part.in_child_socket), (part.out_socket, part.out_child_socket)]
        if role == "held":
            pairs.reverse()
        weapon = session.weapon
        for body, child_name in pairs:
            if body != name:
                continue
            child = None
            if weapon is not None and child_name:
                child = (self._edits.socket(weapon.game_path, child_name)
                         if self._edits is not None else None) or weapon.sockets.get(child_name)
            return name, child
        return "", None

    def _mirror_over_other_shoulder(self) -> None:
        """Mirror the selected item across the body and write its body point back, per file."""

        from . import carry_plan
        from .clip_names import part_label

        session, edits = self._session, self._edits
        name, child = self._other_shoulder_target()
        if session is None or edits is None or not name:
            self.statusBar().showMessage(
                "Select the body point the item hangs from on the back first.")
            return
        try:
            solved = carry_plan.plan_other_shoulder(edits, session.model, name, child,
                                                    session.bind_hierarchy)
        except carry_plan.MirrorError as exc:
            self.statusBar().showMessage(str(exc))
            return
        try:
            for result in solved:
                edits.set_translation(result.socket_file, name, result.socket.translation)
                edits.set_rotation_quaternion(result.socket_file, name, result.socket.rotation)
        except EditError as exc:
            self.statusBar().showMessage(str(exc))
            return
        self._after_edit()
        self._refresh_meshes()
        usage = session.usage(name)
        others = [p for p in dict.fromkeys((*usage.stowed, *usage.held))
                  if p != self._selected_part]
        if others:
            listed = ", ".join(part_label(p) for p in others[:4])
            if len(others) > 4:
                self.statusBar().showMessage(
                    f"Mirrored {socket_label(name)} over the other shoulder. It also moves "
                    f"{listed} and {len(others) - 4} more.")
            else:
                self.statusBar().showMessage(
                    f"Mirrored {socket_label(name)} over the other shoulder. It also moves "
                    f"{listed}.")
        else:
            self.statusBar().showMessage(
                f"Mirrored {socket_label(name)} over the other shoulder.")

    def _hang_like_sources(self):
        """Other items' copies of the selected item's own point, for Hang like."""

        from . import carry_plan

        session = self._session
        name = self._selected_socket
        weapon = session.weapon if session is not None else None
        if weapon is None or not name or name not in weapon.sockets:
            return []
        current = (self._edits.socket(weapon.game_path, name) if self._edits is not None
                   else None) or weapon.sockets.get(name)
        return carry_plan.hang_like_sources(session.weapons(), weapon.game_path, name, current)

    def _hang_like(self, source) -> None:
        """Take over another item's copy of the selected point, in this item's own file."""

        session, edits = self._session, self._edits
        name = self._selected_socket
        weapon = session.weapon if session is not None else None
        if edits is None or weapon is None or not name or name not in weapon.sockets:
            return
        if len(self._point_users(name)) > 1:
            return
        try:
            edits.set_translation(weapon.game_path, name, source.socket.translation)
            edits.set_rotation_quaternion(weapon.game_path, name, source.socket.rotation)
        except EditError as exc:
            self.statusBar().showMessage(str(exc))
            return
        self._after_edit()
        self._refresh_meshes()
        self.statusBar().showMessage(
            f"{socket_label(name)} now hangs like the {source.label}.")

    def _back_move_target(self):
        """The selected item's own point and the body point it is put away on, or None.

        On the back applies to a point of the selected item's own file, shown put away, on a
        body point of a character with a skeleton, when the item lies flat to the back.
        """

        from . import back_move

        session, edits = self._session, self._edits
        name = self._selected_socket
        weapon = session.weapon if session is not None else None
        if (edits is None or weapon is None or not name or name not in weapon.sockets
                or session.bind_hierarchy is None
                or (self._mesh_role_box.currentData() or "held") == "held"
                or weapon.game_path not in set(edits.paths)):
            return None
        body_name = self._attached_body_socket(name)
        body = next((s for s in session.body_sockets() if s.name == body_name), None)
        if body is None:
            return None
        child = edits.socket(weapon.game_path, name) or weapon.sockets.get(name)
        game_child = edits.original_socket(weapon.game_path, name) or child
        try:
            back_move.back_plane(back_move.weapon_world(session.bind_hierarchy, body, game_child))
        except back_move.BackMoveError:
            return None
        in_step = back_move.in_step_files(session.weapons(), edits, weapon.game_path, name,
                                          hierarchy=session.bind_hierarchy, body_socket=body)
        return back_move.BackMoveTarget(weapon.game_path, child, game_child, body,
                                        tuple(in_step))

    def _move_on_back(self, sign: float) -> None:
        """One step of the chosen On the back move, in every file in step with this one."""

        from . import back_move

        target = self._back_move_target()
        if target is None:
            self.statusBar().showMessage(
                "Select the item's own point, shown put away on the back, first.")
            return
        key = str(self._back_move_box.currentData() or "out")
        if key in back_move.TURNS:
            amount = sign * float(self._angle_box.currentData() or 5.0)
        else:
            amount = sign * self._snap_step()
        in_step = target.in_step if self._back_in_step_box.isChecked() else ()
        try:
            plan = back_move.plan_back_move(
                self._session.bind_hierarchy, target.body_socket, target.socket_file,
                target.child, target.game_child, key=key, amount=amount, in_step=in_step)
        except back_move.BackMoveError as exc:
            self.statusBar().showMessage(str(exc))
            return
        edits = self._edits
        try:
            with edits.undo_step():  # one Undo puts every file back together
                for path, socket in plan.sockets:
                    edits.set_translation(path, socket.name, socket.translation)
                    edits.set_rotation_quaternion(path, socket.name, socket.rotation)
        except EditError as exc:
            self.statusBar().showMessage(str(exc))
            return
        self._after_edit()
        self._refresh_meshes()
        label = self._back_move_box.currentText()
        if len(plan.files) > 1:
            self.statusBar().showMessage(
                f"{label}: moved {socket_label(target.child.name)} in {len(plan.files)} files.")
        else:
            self.statusBar().showMessage(f"{label}: moved {socket_label(target.child.name)}.")

    def _export(self) -> None:
        from cdmw.core.protected_roots import ProtectedGameFolderWrite

        if self._edits is None or not self._edits.modified_paths():
            return
        target = QFileDialog.getExistingDirectory(self, "Export edited files to")
        if not target:
            return
        try:
            written = self._edits.write(target)
        except (ProtectedGameFolderWrite, OSError) as exc:
            QMessageBox.warning(self, "Export failed", str(exc))
            return
        QMessageBox.information(
            self,
            "Exported",
            f"Wrote {len(written)} file(s) under:\n{target}\n\n" + "\n".join(written[:12]),
        )
