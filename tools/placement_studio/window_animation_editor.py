"""The Edit animation tab: change an animation, or make a new one, and put it in the mod.

Everything here drives `tools.paa_motion.edit`. The tab holds one `ClipEdit` -- a base
clip and the layers on top of it -- and re-renders it in the background after every
change, swapping the result into playback so the character shows it at once. Nothing is
written until the animator chooses Add to Your mod (which replaces one game animation, as
one change in the mod) or exports a file.

Where the base comes from:

* **Edit the animation that is playing** -- whatever the Animations tab last played.
* **Start from this pose** -- a new animation that holds the pose on screen, to key from.
* **Import from Blender** -- a `.glb`/`.gltf` exported here, animated in Blender, and
  exported again (`tools.paa_motion.gltf_import`).

The key timeline above the sections shows the selected bone's pose keys and the selected
hand or foot's reach keys; dragging a key retimes it. While the tab is open, clicking near a
joint in the view picks that bone.
"""

from __future__ import annotations

import math
import re
from typing import List, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QCompleter,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from cdmw.services.active_ui_translation import translate_active_ui_text

from .key_timeline import Band, KeyTimeline, Lane
from .model import Quat

#: How long the editor waits after the last change before baking a new preview.
_RENDER_DELAY_MS = 120


def _unit_basis(matrix):
    """Normalized row-vector XYZ basis from a 4x4 row-major matrix."""

    def _norm3(v):
        ln = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2]) or 1.0
        return (v[0] / ln, v[1] / ln, v[2] / ln)

    return _norm3(matrix[0:3]), _norm3(matrix[4:7]), _norm3(matrix[8:11])


def _hint(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("HintLabel")
    label.setWordWrap(True)
    return label


def _region_label(name: str) -> str:
    """A body region from `tools.paa_motion.edit.body_regions`, in the user's language.

    That module sits outside the localization scan, so its names are spelled out here where
    they are shown.
    """

    labels = {
        "Left arm": translate_active_ui_text("Left arm"),
        "Right arm": translate_active_ui_text("Right arm"),
        "Left leg": translate_active_ui_text("Left leg"),
        "Right leg": translate_active_ui_text("Right leg"),
        "Head and neck": translate_active_ui_text("Head and neck"),
        "Upper body": translate_active_ui_text("Upper body"),
        "Lower body": translate_active_ui_text("Lower body"),
        "Whole body": translate_active_ui_text("Whole body"),
    }
    return labels.get(name, name)


def _limb_label(name: str) -> str:
    """A hand or foot from `tools.paa_motion.edit.limb_ends`, in the user's language."""

    labels = {
        "Left hand": translate_active_ui_text("Left hand"),
        "Right hand": translate_active_ui_text("Right hand"),
        "Left foot": translate_active_ui_text("Left foot"),
        "Right foot": translate_active_ui_text("Right foot"),
    }
    return labels.get(name, name)


def _retimed_keys(keys, frame: int, to: int):
    """`keys` with the one at `frame` moved to `to`, replacing any key already there."""

    from dataclasses import replace

    moved = [replace(key, frame=to) if key.frame == frame else key
             for key in keys if key.frame != to or key.frame == frame]
    return tuple(sorted(moved, key=lambda key: key.frame))


def _explain(message: str) -> str:
    """The motion library's refusals a modder can actually meet, in the user's language."""

    if "distance (LOD) copy" in message:
        return translate_active_ui_text(
            "This is a distance (LOD) copy of an animation. Edit the full animation instead; "
            "the game uses the full one up close.")
    if "matches a bone of this character" in message:
        return translate_active_ui_text(
            "No animated node in the file matches a bone of this character. Export from "
            "Motion & Combat first, and keep the bone names Blender shows.")
    if "has no animation" in message:
        return translate_active_ui_text("The file has no animation in it.")
    if "cut short" in message:
        return translate_active_ui_text("The file is damaged or cut short. Export it again.")
    if "sparse data" in message:
        return translate_active_ui_text(
            "The file stores its keys as sparse data. Export it again without that option.")
    if "Nothing is left" in message:
        return translate_active_ui_text(
            "Nothing is left of the animation. Set the two times further apart.")
    return message


def _file_stem(label: str, fallback: str = "animation") -> str:
    """A label as a file name. Blender's action names hold characters Windows refuses."""

    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(label or "")).strip(" ._")
    return stem or fallback


def _same_rest_pose(one, other) -> bool:
    """Whether two skeletons hold the same bones, resting the same way."""

    from tools.paa_motion.pose import bind_transform

    first, second = (list(getattr(rig, "bones", ()) or ()) for rig in (one, other))
    if len(first) != len(second):
        return False
    for a, b in zip(first, second):
        if a.name_hash != b.name_hash or a.parent_index != b.parent_index:
            return False
        rest, rest_b = bind_transform(a), bind_transform(b)
        if any(abs(x - y) > 1e-4 for x, y in zip(
                rest.translation + rest.rotation + rest.scale, rest_b.translation + rest_b.rotation + rest_b.scale)):
            return False
    return True


def _spin(minimum: float, maximum: float, step: float, decimals: int, suffix: str = "") -> QDoubleSpinBox:
    box = QDoubleSpinBox()
    box.setRange(minimum, maximum)
    box.setSingleStep(step)
    box.setDecimals(decimals)
    box.setKeyboardTracking(False)
    if suffix:
        box.setSuffix(suffix)
    return box


class AnimationEditorMixin:
    """The Edit animation tab. Mixed into `PlacementStudioWindow`."""

    # ── construction ────────────────────────────────────────────────

    def _init_animation_editor_state(self) -> None:
        """The edit in progress, which other tabs ask about before this one is ever built."""

        self._clip_edit = None
        self._clip_edit_entry = None
        self._clip_edit_label = ""
        self._clip_edit_target = ""
        self._clip_edit_redo: List[object] = []
        self._clip_edit_undo: List[object] = []
        self._clip_edit_rendered = None
        self._clip_edit_rendered_for = None
        self._clip_edit_from_game = False
        self._clip_edit_pending = None
        self._clip_edit_autoload_entry = None
        self._motion_visuals_cache = None
        self._motion_base_root_cache = None
        self._clip_edit_syncing = False
        self._clip_edit_ops: dict = {}
        self._clip_edit_saved_edit = None
        self._mocap_raw_clip = None
        self._mocap_base_clip = None
        self._mocap_cleanup_opts = None
        self._mocap_applying = False
        self._pose_clipboard = None
        self._clip_edit_timer = QTimer(self)
        self._clip_edit_timer.setSingleShot(True)
        self._clip_edit_timer.setInterval(_RENDER_DELAY_MS)
        self._clip_edit_timer.timeout.connect(self._render_clip_edit)
        self._bridge_anim_controller = None
        self._bridge_anim_model = ""
        #: The clip that went to Blender and the game file it replaces, for when it comes back.
        self._bridge_sent_clip = None
        self._pending_blender_hub_animation = None
        self._bridge_poll_timer = QTimer(self)
        self._bridge_poll_timer.setInterval(400)
        self._bridge_poll_timer.timeout.connect(self._poll_animation_bridge)
        init_live = getattr(self, "_init_live_mocap_state", None)
        if callable(init_live):
            init_live()

    def _build_animation_editor_tab(self) -> QWidget:
        from . import ui_kit as kit

        self._clip_edit_title = QLabel("Nothing to edit yet. Play an animation in Moves, or choose Get an "
                                       "animation from…")
        self._clip_edit_title.setObjectName("SectionTitle")
        self._clip_edit_title.setWordWrap(True)
        self._new_length = _spin(0.1, 60.0, 0.5, 2, " s")
        self._new_length.setValue(2.0)
        self._new_length.setToolTip("How long a new animation is.")
        self._clip_edit_picker_search = QLineEdit()
        self._clip_edit_picker_search.setPlaceholderText("Search clips to load & edit…")
        self._clip_edit_picker_search.setClearButtonEnabled(True)
        self._clip_edit_picker_search.textChanged.connect(self._on_clip_edit_picker_search)
        self._clip_edit_picker_search.returnPressed.connect(self._load_picked_clip_for_edit)
        self._clip_edit_picker_combo = QComboBox()
        self._clip_edit_picker_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self._clip_edit_picker_combo.setMinimumContentsLength(22)
        self._clip_edit_picker_combo.setToolTip("Pick any clip directly without leaving Animate.")
        self._clip_edit_picker_load_button = QPushButton("Load clip")
        self._clip_edit_picker_load_button.setToolTip("Load this clip and start editing it here.")
        self._clip_edit_picker_load_button.clicked.connect(self._load_picked_clip_for_edit)
        self._clip_edit_picker_status = _hint("")
        self._clip_edit_picker_status.setVisible(False)
        page = kit.InspectorPage()

        # ── 1. Create & Capture (Creator-first entry) ─────────────────
        create_form = kit.Form()
        create_form.add_wide(self._clip_edit_title)

        # Every way to get an animation is one menu; what is chosen most stands first.
        self._get_animation_button = QPushButton(translate_active_ui_text("Get an animation from…"))
        self._get_animation_button.setObjectName("EditorPrimaryButton")
        self._get_animation_button.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self._get_animation_button.setToolTip(
            "Start from what is playing, a webcam, a video, a motion capture file, Blender or another rig.")
        self._get_animation_menu = QMenu(self._get_animation_button)
        self._get_animation_menu.setToolTipsVisible(True)
        self._get_animation_actions = {}
        for entry in (
            ("playing", "The animation playing now", "Edit a copy of the animation playing on the character.",
             self._start_clip_edit),
            ("pose", "The pose on screen", "A new animation that holds this pose. Key the bones that should move.",
             self._start_from_pose),
            ("blank", "Nothing (blank, bind pose)", "", self._start_blank_clip),
            None,
            ("webcam", "Webcam, live (Experimental)",
             "Attach your webcam live to this 3D character so it copies your moves in real time.",
             self._toggle_live_mocap_panel),
            ("video", "Video or webcam recording (Experimental)…",
             "Track body motion from an .mp4/.mov video or webcam directly onto this character.",
             self._open_mocap_studio),
            ("mocap", "Motion capture file (Experimental)…",
             "Import .bvh, Mixamo/SMPL/Rokoko .glb/.gltf, or .fbx animations onto Bip01.",
             self._open_mocap_import),
            None,
            ("blender_file", "Blender file (.glb, .gltf)…",
             "Read an animation made in Blender. Export it from here first, so the bone names match.",
             self._import_from_blender),
            ("other_rig", "Another rig's .paa…", "", self._retarget_paa_from_other_rig),
        ):
            if entry is None:
                self._get_animation_menu.addSeparator()
                continue
            key, label, tooltip, run = entry
            action = self._get_animation_menu.addAction(translate_active_ui_text(label), run)
            if tooltip:
                action.setToolTip(translate_active_ui_text(tooltip))
            self._get_animation_actions[key] = action
        self._get_animation_button.setMenu(self._get_animation_menu)

        # Shown while the webcam puppet runs, to close it again.
        self._live_mocap_toggle_button = QPushButton(translate_active_ui_text("Close Live Puppet"))
        self._live_mocap_toggle_button.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self._live_mocap_toggle_button.clicked.connect(self._toggle_live_mocap_panel)
        self._live_mocap_toggle_button.setVisible(False)

        self._bridge_edit_blender_button = QPushButton("Edit in Blender (Experimental)")
        self._bridge_edit_blender_button.setToolTip(
            "Open Blender directly via CDMW Blender Bridge with this clip & rig loaded."
        )
        self._bridge_edit_blender_button.clicked.connect(self._edit_clip_in_blender)
        self._bridge_apply_blender_button = QPushButton("Apply from Blender")
        self._bridge_apply_blender_button.setToolTip(
            "Import the animation sent back from Blender into Animate."
        )
        self._bridge_apply_blender_button.setEnabled(False)
        self._bridge_apply_blender_button.setVisible(False)
        self._bridge_apply_blender_button.clicked.connect(self._apply_clip_from_blender)
        self._bridge_blender_status = _hint("")
        self._bridge_blender_status.setWordWrap(True)
        self._bridge_blender_status.setVisible(False)

        self._export_animation_button = QPushButton("Export…")
        self._export_animation_button.setToolTip("Write the animation for Blender, or as a motion pack.")
        self._export_animation_menu = QMenu(self._export_animation_button)
        for_blender = self._export_animation_menu.addAction("For Blender (.glb)…", self._export_for_blender)
        for_blender.setToolTip(
            "In Blender: File > Import > glTF 2.0, animate the joints, then File > Export > glTF 2.0 with "
            "animation, and get it back with Blender file.")
        self._export_animation_menu.setToolTipsVisible(True)
        self._export_animation_menu.addAction(
            translate_active_ui_text("Motion Pack (.fapspack)…"), self._export_motion_pack)
        self._export_animation_button.setMenu(self._export_animation_menu)

        create_form.add_wide(kit.row(self._get_animation_button, self._live_mocap_toggle_button))
        create_form.add(
            "Blender",
            kit.row(self._bridge_edit_blender_button, self._bridge_apply_blender_button,
                    self._export_animation_button),
        )

        self._edit_show_paths = QCheckBox("3D paths && handles")
        self._edit_show_paths.setChecked(True)
        self._edit_show_paths.setToolTip(
            "Draw the root floor trajectory, hand/foot arcs, and draggable handles in the 3D view.")
        self._edit_show_paths.toggled.connect(self._refresh_motion_visuals)
        self._edit_show_ghosts = QCheckBox("Pose ghosts")
        self._edit_show_ghosts.setChecked(False)
        self._edit_show_ghosts.setToolTip(
            "Show translucent onion-skin poses along the animation timeline.")
        self._edit_show_ghosts.toggled.connect(self._refresh_motion_visuals)
        create_form.add("3D overlays", kit.row(self._edit_show_paths, self._edit_show_ghosts))
        create_form.add_wide(self._bridge_blender_status)
        page.add(kit.Section("Animation", create_form, expanded=True))
        page.add(self._build_live_mocap_section())

        self._clip_edit_body = QWidget()
        body = QVBoxLayout(self._clip_edit_body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(2)
        # Under the view / in the bottom Sequencer Dock while Moves & Animation > Animate (or an edit) is active.
        self._key_timeline = KeyTimeline()
        self._key_timeline.set_label_width(150)
        self._key_timeline.seek_requested.connect(self._seek_from_timeline)
        self._key_timeline.scrub_state_changed.connect(self._on_timeline_scrub_state_changed)
        self._key_timeline.key_moved.connect(self._move_key_on_timeline)
        self._key_timeline.key_removed.connect(self._remove_key_on_timeline)
        combat_tl = self._built_attr("_combat_timeline") if hasattr(self, "_built_attr") else None
        if combat_tl is not None:
            self._key_timeline.set_view(combat_tl.zoom(), combat_tl.scroll_seconds(), combat_tl.time_unit())
        self._key_timeline.setVisible(False)
        seq = getattr(self, "_sequencer_layout", None)
        if seq is not None:
            seq.addWidget(self._key_timeline)
        else:
            self._view_footer.addWidget(self._key_timeline)

        # ── 2. Tune Motion (Cleanup + Trim/Stretch) ───────────────────
        self._mocap_cleanup_widget = QWidget()
        mc_layout = QVBoxLayout(self._mocap_cleanup_widget)
        mc_layout.setContentsMargins(0, 0, 0, 6)
        mc_layout.setSpacing(4)
        from PySide6.QtWidgets import QSlider, QSpinBox

        mc_form = kit.Form()
        smooth_row = QHBoxLayout()
        smooth_row.setContentsMargins(0, 0, 0, 0)
        smooth_row.setSpacing(6)
        self._mocap_smooth_slider = QSlider(Qt.Orientation.Horizontal)
        self._mocap_smooth_slider.setRange(0, 100)
        self._mocap_smooth_slider.setValue(35)
        self._mocap_smooth_label = QLabel("35%")
        self._mocap_smooth_slider.valueChanged.connect(lambda v: self._mocap_smooth_label.setText(f"{v}%"))
        self._mocap_smooth_slider.valueChanged.connect(
            lambda _v: None if self._mocap_smooth_slider.isSliderDown() else self._reapply_mocap_cleanup()
        )
        self._mocap_smooth_slider.sliderReleased.connect(self._reapply_mocap_cleanup)
        smooth_row.addWidget(self._mocap_smooth_slider, 1)
        smooth_row.addWidget(self._mocap_smooth_label)
        mc_form.add("Smoothing", smooth_row)

        self._mocap_in_place_box = QCheckBox("Lock in place")
        self._mocap_upper_body_box = QCheckBox("Upper body only")
        self._mocap_preserve_grip_box = QCheckBox("Keep weapon grip")
        self._mocap_preserve_grip_box.setChecked(True)
        self._mocap_foot_lock_box = QCheckBox("Lock feet to floor")
        self._mocap_foot_lock_box.setChecked(True)
        self._mocap_fit_contacts_box = QCheckBox(translate_active_ui_text("Fit contacts && clearance"))
        self._mocap_joint_limits_box = QCheckBox(translate_active_ui_text("Anatomical joint limits"))
        self._mocap_loop_spin = QSpinBox()
        self._mocap_loop_spin.setRange(0, 30)
        self._mocap_loop_spin.setSuffix(" f")
        for box in (
            self._mocap_in_place_box,
            self._mocap_upper_body_box,
            self._mocap_preserve_grip_box,
            self._mocap_foot_lock_box,
            self._mocap_fit_contacts_box,
            self._mocap_joint_limits_box,
        ):
            box.toggled.connect(self._reapply_mocap_cleanup)
        self._mocap_loop_spin.valueChanged.connect(self._reapply_mocap_cleanup)
        mc_form.add("Cleanup", kit.row(self._mocap_in_place_box, self._mocap_upper_body_box))
        mc_form.add("", kit.row(self._mocap_preserve_grip_box, self._mocap_foot_lock_box))
        mc_form.add("", kit.row(self._mocap_fit_contacts_box, self._mocap_joint_limits_box))
        mc_form.add("Loop blend", self._mocap_loop_spin)
        mc_layout.addWidget(kit.Section("Mocap Cleanup", mc_form, expanded=True))
        self._mocap_cleanup_widget.setVisible(False)
        body.addWidget(self._mocap_cleanup_widget)

        body.addWidget(kit.section_from_group(self._build_timing_box(), "Tune Motion"))

        page.add(self._clip_edit_body)

        # ── 3. Advanced / Manual Editing (collapsed by default) ───────
        adv_holder = QWidget()
        adv_layout = QVBoxLayout(adv_holder)
        adv_layout.setContentsMargins(0, 0, 0, 0)
        adv_layout.setSpacing(4)

        sources = kit.Form()
        sources.add("Choose clip", self._clip_edit_picker_search)
        pick_row = QHBoxLayout()
        pick_row.setContentsMargins(0, 0, 0, 0)
        pick_row.setSpacing(4)
        pick_row.addWidget(self._clip_edit_picker_combo, 1)
        pick_row.addWidget(self._clip_edit_picker_load_button)
        sources.add("", pick_row)
        sources.add_wide(self._clip_edit_picker_status)
        sources.add("Length", self._new_length, tooltip="How long a new animation is.")
        adv_layout.addWidget(sources)

        self._advanced_edit_layers = QWidget()
        layers_layout = QVBoxLayout(self._advanced_edit_layers)
        layers_layout.setContentsMargins(0, 0, 0, 0)
        layers_layout.setSpacing(2)
        layers_layout.addWidget(kit.section_from_group(self._build_pose_box(), expanded=False))
        layers_layout.addWidget(kit.section_from_group(self._build_reach_box(), expanded=False))
        layers_layout.addWidget(kit.section_from_group(self._build_splice_box(), "Borrow body parts",
                                                       expanded=False))
        layers_layout.addWidget(kit.section_from_group(self._build_join_box(), "Join another animation",
                                                       expanded=False))
        layers_layout.addWidget(kit.section_from_group(self._build_facial_box(),
                                                       translate_active_ui_text("Facial expressions"),
                                                       expanded=False))
        adv_layout.addWidget(self._advanced_edit_layers)
        self._advanced_edit_section = kit.Section("Advanced / Manual Editing", adv_holder, expanded=False)
        page.add(self._advanced_edit_section)
        self._refresh_clip_edit_picker()

        from .layout_util import fit_popup

        self._clip_edit_target_label = kit.AutoHideHint("")
        self._clip_edit_target_button = QPushButton("Use the selected animation")
        self._clip_edit_target_button.setToolTip(
            "Replace the animation selected in Moves > Raw .paa clips instead. The game keeps "
            "asking for that file and gets this motion.")
        self._clip_edit_target_button.clicked.connect(self._choose_clip_edit_target)
        self._clip_edit_add_button = kit.primary("Add to Your mod")
        self._clip_edit_add_button.setDefault(True)
        self._clip_edit_add_button.clicked.connect(self._add_clip_edit_to_mod)
        self._clip_edit_export_button = QPushButton("Export .paa…")
        self._clip_edit_export_button.setToolTip("Write the animation file on its own.")
        self._clip_edit_export_button.clicked.connect(self._export_clip_edit)
        self._clip_edit_undo_button = QPushButton("Undo edit")
        self._clip_edit_undo_button.clicked.connect(self._undo_clip_edit)
        self._clip_edit_reset_button = QPushButton("Reset edits")
        self._clip_edit_reset_button.setToolTip("Back to the animation you started from.")
        self._clip_edit_reset_button.clicked.connect(self._reset_clip_edit)
        self._clip_edit_scope_combo = QComboBox()
        self._clip_edit_scope_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self._clip_edit_scope_combo.setMinimumContentsLength(18)
        self._clip_edit_scope_combo.addItem("Replace original .paa everywhere", "replace")
        self._clip_edit_scope_combo.addItem("This move only (custom .paa — experimental)", "move_only")
        fit_popup(self._clip_edit_scope_combo)
        self._clip_edit_scope_combo.setToolTip(
            "Either overwrite the vanilla .paa path everywhere, or write a new custom .paa and "
            "repoint just the open chart move to it.")
        self._clip_edit_status = kit.AutoHideHint("")
        footer = QWidget()
        footer_layout = QVBoxLayout(footer)
        footer_layout.setContentsMargins(0, 0, 0, 0)
        footer_layout.setSpacing(3)
        scope_row = QHBoxLayout()
        scope_row.setContentsMargins(0, 0, 0, 0)
        scope_row.setSpacing(6)
        scope_row.addWidget(kit.caption("Scope"))
        scope_row.addWidget(self._clip_edit_scope_combo, 1)
        footer_layout.addLayout(scope_row)
        footer_layout.addWidget(self._clip_edit_target_label)
        footer_layout.addWidget(kit.row(
            self._clip_edit_target_button, self._clip_edit_undo_button, self._clip_edit_reset_button))
        footer_layout.addWidget(kit.row(
            None, self._clip_edit_export_button, self._clip_edit_add_button, stretch=False))
        footer_layout.addWidget(self._clip_edit_status)
        self._clip_blend_note = kit.AutoHideHint("")
        self._clip_blend_note.setTextFormat(Qt.TextFormat.PlainText)
        footer_layout.addWidget(self._clip_blend_note)
        page.set_footer(footer)
        self._animation_editor_page = page
        self._refresh_clip_edit_controls()
        return page

    def _build_pose_box(self) -> QGroupBox:
        from . import ui_kit as kit

        box = QGroupBox("2. Pose a bone")
        layout = QVBoxLayout(box)
        box.setToolTip((
            "Pick a bone here or click its joint in the view, move the playhead on the timeline "
            "above to a moment, and turn or move the bone. That sets a key there, on top of what "
            "the animation already does. Between keys the bone eases from one to the next; "
            "before the first and after the last it holds."
        ))
        gizmo_row = QHBoxLayout()
        gizmo_row.addWidget(QLabel("3D gizmo:"))
        self._pose_gizmo_switch = kit.Segmented((
            ("off", "Orbit", "Left-drag in the 3D view orbits the camera."),
            ("rotate", "Rotate", "Drag the 3D rings or view to twist the selected bone."),
            ("move", "Move", "Drag in the 3D view to translate the selected bone."),
        ), value="rotate")
        self._pose_gizmo_switch.setToolTip(
            "Drag the selected bone directly in the 3D view (right-drag or Alt+drag to orbit)."
        )
        self._pose_gizmo_switch.changed.connect(self._on_pose_gizmo_mode_changed)
        gizmo_row.addWidget(self._pose_gizmo_switch)
        gizmo_row.addStretch(1)
        layout.addLayout(gizmo_row)

        row = QHBoxLayout()
        row.addWidget(QLabel("Bone:"))
        self._pose_bone_box = QComboBox()
        self._pose_bone_box.setEditable(True)
        self._pose_bone_box.setInsertPolicy(QComboBox.NoInsert)
        completer = QCompleter(self._pose_bone_box.model(), self._pose_bone_box)
        completer.setFilterMode(Qt.MatchContains)
        completer.setCaseSensitivity(Qt.CaseInsensitive)
        self._pose_bone_box.setCompleter(completer)
        self._pose_bone_box.setMinimumContentsLength(18)
        self._pose_bone_box.currentIndexChanged.connect(self._on_pose_bone_changed)
        row.addWidget(self._pose_bone_box, 1)
        self._pose_smooth = QCheckBox("Ease between keys")
        self._pose_smooth.setChecked(True)
        self._pose_smooth.toggled.connect(self._on_pose_smooth_toggled)
        row.addWidget(self._pose_smooth)
        layout.addLayout(row)

        pose_tools = QHBoxLayout()
        self._pose_copy_button = QPushButton("Copy pose")
        self._pose_copy_button.setToolTip("Copy all bone poses at the current playhead frame.")
        self._pose_copy_button.clicked.connect(self._copy_pose_at_frame)
        self._pose_paste_button = QPushButton("Paste pose")
        self._pose_paste_button.setToolTip("Paste the copied pose as keys at the playhead frame.")
        self._pose_paste_button.setEnabled(False)
        self._pose_paste_button.clicked.connect(self._paste_pose_at_frame)
        self._pose_mirror_button = QPushButton("Mirror pose (L↔R)")
        self._pose_mirror_button.setToolTip("Flip the pose at the playhead frame left-to-right.")
        self._pose_mirror_button.clicked.connect(self._mirror_pose_at_frame)
        pose_tools.addWidget(self._pose_copy_button)
        pose_tools.addWidget(self._pose_paste_button)
        pose_tools.addWidget(self._pose_mirror_button)
        pose_tools.addStretch(1)
        layout.addLayout(pose_tools)

        form = QFormLayout()
        turns = QHBoxLayout()
        self._pose_turn = []
        for axis in ("X", "Y", "Z"):
            spin = _spin(-180.0, 180.0, 1.0, 1, "°")
            spin.setPrefix(f"{axis} ")
            spin.valueChanged.connect(self._on_pose_value_changed)
            turns.addWidget(spin)
            self._pose_turn.append(spin)
        turns.addStretch(1)
        form.addRow("Turn:", turns)
        moves = QHBoxLayout()
        self._pose_move = []
        for axis in ("X", "Y", "Z"):
            spin = _spin(-100.0, 100.0, 0.5, 1, " cm")
            spin.setPrefix(f"{axis} ")
            spin.valueChanged.connect(self._on_pose_value_changed)
            moves.addWidget(spin)
            self._pose_move.append(spin)
        moves.addStretch(1)
        form.addRow("Move:", moves)
        layout.addLayout(form)

        row = QHBoxLayout()
        row.addWidget(QLabel("Keys:"))
        self._pose_keys = QListWidget()
        self._pose_keys.setMaximumHeight(90)
        self._pose_keys.setSelectionMode(QAbstractItemView.SingleSelection)
        self._pose_keys.itemDoubleClicked.connect(self._jump_to_pose_key)
        row.addWidget(self._pose_keys, 1)
        buttons = QVBoxLayout()
        self._pose_remove_key = QPushButton("Remove key here")
        self._pose_remove_key.clicked.connect(self._remove_pose_key)
        buttons.addWidget(self._pose_remove_key)
        self._pose_clear_bone = QPushButton("Clear this bone")
        self._pose_clear_bone.clicked.connect(self._clear_pose_bone)
        buttons.addWidget(self._pose_clear_bone)
        buttons.addStretch(1)
        row.addLayout(buttons)
        layout.addLayout(row)
        return box

    def _build_reach_box(self) -> QGroupBox:
        box = QGroupBox("3. Reach with a hand or foot")
        layout = QVBoxLayout(box)
        box.setToolTip((
            "Move a hand or foot and the arm or leg bends to get it there. Plant it to keep it "
            "where it is while the body moves, such as a foot on the ground or a hand on a hilt; "
            "Let go gives it back to the animation."
        ))
        row = QHBoxLayout()
        row.addWidget(QLabel("Hand or foot:"))
        self._reach_end_box = QComboBox()
        self._reach_end_box.currentIndexChanged.connect(self._on_reach_end_changed)
        row.addWidget(self._reach_end_box, 1)
        self._reach_keep_angle = QCheckBox("Keep its angle")
        self._reach_keep_angle.setChecked(True)
        self._reach_keep_angle.setToolTip(
            "Keep the hand or foot turned the way the animation has it while the arm or leg moves.")
        self._reach_keep_angle.toggled.connect(self._on_reach_angle_toggled)
        row.addWidget(self._reach_keep_angle)
        layout.addLayout(row)

        form = QFormLayout()
        moves = QHBoxLayout()
        self._reach_move = []
        for prefix in (translate_active_ui_text("Leftward"), translate_active_ui_text("Upward"),
                       translate_active_ui_text("Ahead")):
            spin = _spin(-150.0, 150.0, 1.0, 1, " cm")
            spin.setPrefix(f"{prefix} ")
            spin.valueChanged.connect(self._on_reach_value_changed)
            moves.addWidget(spin)
            self._reach_move.append(spin)
        moves.addStretch(1)
        form.addRow("Move:", moves)
        self._reach_weight = _spin(0.0, 100.0, 5.0, 0, " %")
        self._reach_weight.setValue(100.0)
        self._reach_weight.setMaximumWidth(self._reach_weight.fontMetrics().horizontalAdvance("100 %") + 48)
        self._reach_weight.setToolTip(
            "How far it reaches: 0 % leaves the arm or leg as the animation has it.")
        self._reach_weight.valueChanged.connect(self._on_reach_value_changed)
        form.addRow("Strength:", self._reach_weight)

        self._reach_spine_give = _spin(0.0, 100.0, 5.0, 0, " %")
        self._reach_spine_give.setValue(0.0)
        self._reach_spine_give.setMaximumWidth(self._reach_spine_give.fontMetrics().horizontalAdvance("100 %") + 48)
        self._reach_spine_give.setToolTip(translate_active_ui_text(
            "Allow the clavicle and upper spine to follow extreme reaches naturally."
        ))
        self._reach_spine_give.valueChanged.connect(self._on_reach_settings_changed)
        self._reach_joint_limits = QCheckBox(translate_active_ui_text("Joint limits"))
        self._reach_joint_limits.setChecked(True)
        self._reach_joint_limits.setToolTip(translate_active_ui_text(
            "Prevent backward elbow/knee bending and unnatural twists while solving limbs."
        ))
        self._reach_joint_limits.toggled.connect(self._on_reach_settings_changed)
        follow_row = QHBoxLayout()
        follow_row.addWidget(self._reach_spine_give)
        follow_row.addWidget(self._reach_joint_limits)
        follow_row.addStretch(1)
        form.addRow(translate_active_ui_text("Body follow:"), follow_row)
        layout.addLayout(form)

        row = QHBoxLayout()
        self._reach_plant = QPushButton("Plant here")
        self._reach_plant.setToolTip(
            "Hold it where it is at this moment. Plant again later to keep it there until then.")
        self._reach_plant.clicked.connect(self._plant_reach)
        row.addWidget(self._reach_plant)
        self._reach_release = QPushButton("Let go here")
        self._reach_release.setToolTip("From this moment the animation moves it again.")
        self._reach_release.clicked.connect(self._release_reach)
        row.addWidget(self._reach_release)
        row.addStretch(1)
        layout.addLayout(row)

        row = QHBoxLayout()
        row.addWidget(QLabel("Keys:"))
        self._reach_keys = QListWidget()
        self._reach_keys.setMaximumHeight(80)
        self._reach_keys.setSelectionMode(QAbstractItemView.SingleSelection)
        self._reach_keys.itemDoubleClicked.connect(self._jump_to_pose_key)
        row.addWidget(self._reach_keys, 1)
        buttons = QVBoxLayout()
        self._reach_remove_key = QPushButton("Remove key here")
        self._reach_remove_key.clicked.connect(self._remove_reach_key)
        buttons.addWidget(self._reach_remove_key)
        self._reach_clear = QPushButton("Clear this hand or foot")
        self._reach_clear.clicked.connect(self._clear_reach)
        buttons.addWidget(self._reach_clear)
        buttons.addStretch(1)
        row.addLayout(buttons)
        layout.addLayout(row)
        return box

    def _build_join_box(self) -> QGroupBox:
        box = QGroupBox("6. Combo chain — join follow-up clips")
        layout = QVBoxLayout(box)
        box.setToolTip((
            "Snap follow-up animations smoothly after this clip using cross-fade blends. "
            "Each joined clip continues from where the previous clip ends."
        ))
        self._join_chain_strip = QLabel("")
        self._join_chain_strip.setObjectName("ComboChainStrip")
        self._join_chain_strip.setWordWrap(True)
        self._join_chain_strip.setProperty("previewWell", True)
        self._join_chain_strip.setContentsMargins(8, 6, 8, 6)
        layout.addWidget(self._join_chain_strip)
        clip_row = QHBoxLayout()
        self._join_clip_search = QLineEdit()
        self._join_clip_search.setPlaceholderText("Filter follow-up clips…")
        self._join_clip_search.setClearButtonEnabled(True)
        self._join_clip_search.textChanged.connect(self._on_secondary_clip_search)
        self._join_clip_combo = QComboBox()
        self._join_clip_combo.setMinimumContentsLength(18)
        self._join_clip_combo.setToolTip("Follow-up clip to join after this animation.")
        clip_row.addWidget(self._join_clip_search, 1)
        clip_row.addWidget(self._join_clip_combo, 2)
        layout.addLayout(clip_row)
        row = QHBoxLayout()
        row.addWidget(QLabel("Fade:"))
        self._join_blend = _spin(0.0, 3.0, 0.05, 2, " s")
        self._join_blend.setValue(0.25)
        self._join_blend.setToolTip("How long the two animations blend into each other.")
        row.addWidget(self._join_blend)
        self._join_add = QPushButton("Join selected clip")
        self._join_add.clicked.connect(self._add_join)
        row.addWidget(self._join_add)
        row.addStretch(1)
        layout.addLayout(row)
        row = QHBoxLayout()
        self._join_list = QListWidget()
        self._join_list.setMaximumHeight(82)
        self._join_list.currentRowChanged.connect(lambda _row: self._sync_join_buttons())
        row.addWidget(self._join_list, 1)
        actions = QVBoxLayout()
        actions.setSpacing(4)
        self._join_move_up = QPushButton("◀ Earlier")
        self._join_move_up.setToolTip("Move the selected follow-up clip earlier in the combo chain.")
        self._join_move_up.clicked.connect(lambda: self._move_join(-1))
        actions.addWidget(self._join_move_up)
        self._join_move_down = QPushButton("Later ▶")
        self._join_move_down.setToolTip("Move the selected follow-up clip later in the combo chain.")
        self._join_move_down.clicked.connect(lambda: self._move_join(1))
        actions.addWidget(self._join_move_down)
        self._join_remove = QPushButton("Remove")
        self._join_remove.clicked.connect(self._remove_join)
        actions.addWidget(self._join_remove)
        actions.addStretch(1)
        row.addLayout(actions)
        layout.addLayout(row)
        return box

    def _build_facial_box(self) -> QGroupBox:
        box = QGroupBox(translate_active_ui_text("7. Facial expressions"))
        layout = QVBoxLayout(box)
        box.setToolTip(translate_active_ui_text(
            "Layer an additive B_face_com expression .paa clip without touching body animation."
        ))
        self._facial_browse_path = ""
        clip_row = QHBoxLayout()
        self._facial_clip_search = QLineEdit()
        self._facial_clip_search.setPlaceholderText(translate_active_ui_text("Filter expressions…"))
        self._facial_clip_search.setClearButtonEnabled(True)
        self._facial_clip_search.textChanged.connect(self._on_secondary_clip_search)
        self._facial_clip_combo = QComboBox()
        self._facial_clip_combo.setMinimumContentsLength(18)
        self._facial_clip_combo.setToolTip(translate_active_ui_text("Facial expression clip from archive."))
        self._facial_browse_button = QPushButton(translate_active_ui_text("Browse .paa…"))
        self._facial_browse_button.clicked.connect(self._browse_facial_clip)
        clip_row.addWidget(self._facial_clip_search, 1)
        clip_row.addWidget(self._facial_clip_combo, 2)
        clip_row.addWidget(self._facial_browse_button)
        layout.addLayout(clip_row)

        form = QFormLayout()
        self._facial_strength = _spin(0.0, 150.0, 5.0, 0, " %")
        self._facial_strength.setValue(100.0)
        self._facial_start = _spin(0.0, 60.0, 0.05, 2, " s")
        self._facial_start.setValue(0.0)
        self._facial_duration = _spin(0.0, 60.0, 0.05, 2, " s")
        self._facial_duration.setValue(1.0)
        self._facial_fade = _spin(0.0, 2.0, 0.05, 2, " s")
        self._facial_fade.setValue(0.15)
        self._facial_ease = QComboBox()
        for mode in ("smooth", "linear", "ease_in", "ease_out", "sharp"):
            self._facial_ease.addItem(mode, mode)
        self._facial_play_motion = QCheckBox(translate_active_ui_text("Play motion"))
        self._facial_play_motion.setToolTip(translate_active_ui_text(
            "Play the facial clip timeline instead of holding its peak expression pose."
        ))
        top_ctrl = QHBoxLayout()
        top_ctrl.addWidget(self._facial_strength)
        top_ctrl.addWidget(QLabel(translate_active_ui_text("Start:")))
        top_ctrl.addWidget(self._facial_start)
        top_ctrl.addWidget(QLabel(translate_active_ui_text("Duration:")))
        top_ctrl.addWidget(self._facial_duration)
        form.addRow(translate_active_ui_text("Strength:"), top_ctrl)
        bot_ctrl = QHBoxLayout()
        bot_ctrl.addWidget(self._facial_fade)
        bot_ctrl.addWidget(QLabel(translate_active_ui_text("Ease:")))
        bot_ctrl.addWidget(self._facial_ease)
        bot_ctrl.addWidget(self._facial_play_motion)
        bot_ctrl.addStretch(1)
        form.addRow(translate_active_ui_text("Fade:"), bot_ctrl)
        layout.addLayout(form)

        row = QHBoxLayout()
        self._facial_list = QListWidget()
        self._facial_list.setMaximumHeight(74)
        row.addWidget(self._facial_list, 1)
        actions = QVBoxLayout()
        actions.setSpacing(4)
        self._facial_add = QPushButton(translate_active_ui_text("Add"))
        self._facial_add.clicked.connect(self._add_facial_layer)
        actions.addWidget(self._facial_add)
        self._facial_remove = QPushButton(translate_active_ui_text("Remove"))
        self._facial_remove.clicked.connect(self._remove_facial_layer)
        actions.addWidget(self._facial_remove)
        actions.addStretch(1)
        row.addLayout(actions)
        layout.addLayout(row)
        return box

    def _build_timing_box(self) -> QGroupBox:
        from . import ui_kit as kit

        box = QGroupBox("4. Clip Trim, Stretch & Transform")
        box.setToolTip(
            "Edits the .paa clip file itself. To change a move's speed inside an action chart "
            "without editing .paa, use Set Speed."
        )
        outer = QVBoxLayout(box)
        form = kit.Form()
        self._edit_speed = _spin(0.1, 5.0, 0.05, 2, "×")
        self._edit_speed.setValue(1.0)
        self._edit_speed.setToolTip("Above 1 plays faster, below 1 slower.")
        self._edit_hold = _spin(0.0, 60.0, 0.1, 2, " s")
        self._edit_hold.setToolTip("Keep the last pose this long before the animation ends.")
        form.add("Speed:", kit.row(self._edit_speed, kit.caption("Hold the end:"), self._edit_hold))

        self._edit_trim_start = _spin(0.0, 600.0, 0.05, 3, " s")
        self._edit_trim_end = _spin(0.0, 600.0, 0.05, 3, " s")
        form.add("Use the part:", kit.row(QLabel("from"), self._edit_trim_start, QLabel("to"), self._edit_trim_end))

        self._edit_distance = _spin(0.0, 300.0, 5.0, 0, " %")
        self._edit_distance.setValue(100.0)
        self._edit_distance.setToolTip(
            "How far the character travels while it plays. 0 % keeps it in place; height, such "
            "as the bob of a run, is kept.")
        self._edit_yaw = _spin(-180.0, 180.0, 5.0, 1, "°")
        self._edit_yaw.setValue(0.0)
        self._edit_yaw.setToolTip(
            "Turn the root travel and facing direction around vertical Y. Dragging the Root path "
            "handle in the 3D viewport updates this live.")
        form.add("Distance travelled:", kit.row(self._edit_distance, kit.caption("Direction (yaw):"), self._edit_yaw))

        self._edit_reverse = QCheckBox("Play it backwards")
        self._edit_mirror = QCheckBox("Mirror left and right")
        self._edit_mirror.setToolTip(
            "Swap the two sides: a right-handed draw becomes a left-handed one.")
        form.add("", kit.row(self._edit_reverse, self._edit_mirror))
        outer.addWidget(form)
        for spin in (self._edit_speed, self._edit_trim_start, self._edit_trim_end,
                     self._edit_hold, self._edit_distance, self._edit_yaw):
            spin.setMaximumWidth(spin.fontMetrics().horizontalAdvance("000.00 s") + 40)
            spin.valueChanged.connect(self._on_timing_changed)
        for check in (self._edit_reverse, self._edit_mirror):
            check.toggled.connect(self._on_timing_changed)
        return box

    def _build_splice_box(self) -> QGroupBox:
        box = QGroupBox("5. Borrow body parts from another animation")
        layout = QVBoxLayout(box)
        box.setToolTip((
            "Take one part of the body from another clip, for example the arms of a two-hand "
            "draw on a one-hand weapon's legs."
        ))
        clip_row = QHBoxLayout()
        self._splice_clip_search = QLineEdit()
        self._splice_clip_search.setPlaceholderText("Filter donor clips…")
        self._splice_clip_search.setClearButtonEnabled(True)
        self._splice_clip_search.textChanged.connect(self._on_secondary_clip_search)
        self._splice_clip_combo = QComboBox()
        self._splice_clip_combo.setMinimumContentsLength(18)
        self._splice_clip_combo.setToolTip("Donor clip to borrow bone motion from.")
        clip_row.addWidget(self._splice_clip_search, 1)
        clip_row.addWidget(self._splice_clip_combo, 2)
        layout.addLayout(clip_row)
        row = QHBoxLayout()
        row.addWidget(QLabel("Part:"))
        self._splice_region = QComboBox()
        row.addWidget(self._splice_region, 1)
        row.addWidget(QLabel("Mix:"))
        self._splice_weight = _spin(0.0, 100.0, 5.0, 0, " %")
        self._splice_weight.setValue(100.0)
        row.addWidget(self._splice_weight)
        self._splice_add = QPushButton("Borrow from the selected animation")
        self._splice_add.clicked.connect(self._add_splice)
        row.addWidget(self._splice_add)
        layout.addLayout(row)
        row = QHBoxLayout()
        self._splice_list = QListWidget()
        self._splice_list.setMaximumHeight(70)
        row.addWidget(self._splice_list, 1)
        self._splice_remove = QPushButton("Remove")
        self._splice_remove.clicked.connect(self._remove_splice)
        row.addWidget(self._splice_remove, 0, Qt.AlignTop)
        layout.addLayout(row)
        return box

    # ── state ───────────────────────────────────────────────────────

    def _editor_skeleton(self):
        session = self._session
        hierarchy = getattr(session, "hierarchy", None) if session is not None else None
        return getattr(hierarchy, "parsed", None)

    def _editor_frame(self) -> int:
        return int(round(self._playback.frame)) if self._playback.loaded else 0

    def _key_frame(self) -> int:
        """The frame an edit puts its key on. A playing animation is paused there first: the playhead
        would run on, and each step of a drag or a number box would leave a key on another frame."""

        frame = self._editor_frame()
        if self._playback.loaded and self._playback.playing:
            self._stop_playback()
        return frame

    def _begin_clip_edit(self, base, label: str, entry=None, target: str = "", *,
                         from_game: bool = False, skeleton=None) -> None:
        from tools.paa_motion.edit import ClipEdit, body_regions

        self._clip_edit = ClipEdit(base)
        session = getattr(self, "_session", None)
        self._clip_edit_model = getattr(session, "model", "") if session is not None else ""
        # Only a base read straight from the game file it replaces is that file's original;
        # a held pose or an import compared against itself would look like no change at all.
        self._clip_edit_from_game = from_game
        self._clip_edit_rendered = None
        self._clip_edit_rendered_for = None
        self._clip_edit_pending = None
        self._clip_edit_drag_start = None
        self._clip_edit_combat_target = None
        self._clip_edit_label = label
        self._clip_edit_entry = entry
        self._clip_edit_target = target
        self._clip_edit_redo.clear()
        self._clip_edit_undo = []
        self._clip_edit_saved_edit = None
        if skeleton is None:
            skeleton = self._editor_skeleton()
        self._pose_bone_box.blockSignals(True)
        self._pose_bone_box.clear()
        animated = {track.name_hash for track in base.tracks if track.animated}
        bones = sorted(getattr(skeleton, "bones", ()) or (),
                       key=lambda bone: (bone.name_hash not in animated, bone.index))
        for bone in bones:
            self._pose_bone_box.addItem(bone.name, bone.name_hash)
        hand = self._pose_bone_box.findText("Bip01 R Hand")
        self._pose_bone_box.setCurrentIndex(max(0, hand))
        self._pose_bone_box.blockSignals(False)
        self._splice_region.clear()
        for name in body_regions(skeleton) if skeleton is not None else {}:
            self._splice_region.addItem(_region_label(name), name)
        from tools.paa_motion.edit import limb_ends

        self._reach_end_box.blockSignals(True)
        self._reach_end_box.clear()
        for name, name_hash in (limb_ends(skeleton) if skeleton is not None else {}).items():
            self._reach_end_box.addItem(_limb_label(name), name_hash)
        self._reach_end_box.blockSignals(False)
        self._render_clip_edit()
        self._refresh_clip_edit_controls()
        if not getattr(self, "_mocap_applying", False):
            self._mocap_raw_clip = None
            self._mocap_base_clip = None
            self._mocap_cleanup_opts = None
            if "_mocap_cleanup_widget" in self.__dict__:
                self._mocap_cleanup_widget.setVisible(False)
        self._sync_bone_picking()
        sync_footer = getattr(self, "_sync_view_footer", None)
        if callable(sync_footer):
            sync_footer()

    def _has_unsaved_clip_edit(self) -> bool:
        edit = getattr(self, "_clip_edit", None)
        if edit is None or edit is getattr(self, "_clip_edit_saved_edit", None):
            return False
        return (not edit.is_identity) or (not getattr(self, "_clip_edit_from_game", True))

    def _editor_follow_character(self) -> None:
        """Close the edit when the character changes: its bones belong to the old rig.

        Called after every character or weapon load. A different weapon on the same character
        keeps the edit; a different character ends it, as Driven bones and Rig behaviour do,
        and says so rather than re-targeting a clip at a skeleton it was not made for.
        """

        session = getattr(self, "_session", None)
        model = getattr(session, "model", "") if session is not None else ""
        if getattr(self, "_bridge_anim_controller", None) is not None and model != getattr(self, "_bridge_anim_model", ""):
            bridge_timer = getattr(self, "_bridge_poll_timer", None)
            if bridge_timer is not None:
                bridge_timer.stop()
            ctrl = self._bridge_anim_controller
            ctrl.close()
            self._bridge_anim_controller = None
            self._bridge_anim_model = ""
            self._bridge_sent_clip = None
            self._sync_bridge_buttons()
        if getattr(self, "_clip_edit", None) is None:
            return
        if model == self._clip_edit_model:
            return
        changed = self._has_unsaved_clip_edit()
        # Cancel, not `_stop_animation_editor`: that shuts the tasks for good, and a shut task
        # ignores every later submit, so the next edit would never render.
        self._clip_edit_timer.stop()
        bridge_timer = getattr(self, "_bridge_poll_timer", None)
        if bridge_timer is not None:
            bridge_timer.stop()
        ctrl = getattr(self, "_bridge_anim_controller", None)
        if ctrl is not None:
            ctrl.close()
            self._bridge_anim_controller = None
        self._bridge_anim_model = ""
        self._bridge_sent_clip = None
        self._clip_edit_pending = None
        self._clip_edit_drag_start = None
        self._clip_edit_combat_target = None
        self._mocap_raw_clip = None
        self._mocap_base_clip = None
        self._mocap_cleanup_opts = None
        self._pose_clipboard = None
        if "_mocap_cleanup_widget" in self.__dict__:
            self._mocap_cleanup_widget.setVisible(False)
        for name in ("_clip_edit_task", "_splice_task", "_join_task", "_import_task", "_facial_task", "_retarget_rig_task"):
            task = getattr(self, name, None)
            if task is not None:
                task.cancel()
        self._clip_edit = None
        self._clip_edit_redo.clear()
        self._clip_edit_undo = []
        self._clip_edit_saved_edit = None
        self._clip_edit_rendered = self._clip_edit_rendered_for = None
        # The replace target and its entry belong to the old character too: Start a new one
        # from this pose and Import from Blender reuse them, and would put this character's
        # motion over the other character's animation.
        self._clip_edit_target = ""
        self._clip_edit_entry = None
        self._clip_edit_label = ""
        for box in (self._pose_bone_box, self._reach_end_box, self._splice_region):
            box.blockSignals(True)
            box.clear()
            box.blockSignals(False)
        self._clip_edit_title.setText(translate_active_ui_text(
            "Nothing to edit yet. Play an animation in Moves, or choose Get an animation from…"))
        self._refresh_clip_edit_controls()
        self._sync_bone_picking()
        if changed:
            self.statusBar().showMessage(translate_active_ui_text(
                "The animation edit was closed because the character changed. Anything already "
                "added to Your mod is kept."))

    def _current_model(self) -> str:
        session = getattr(self, "_session", None)
        return getattr(session, "model", "") if session is not None else ""

    def _kept_target(self, *, fallback_to_playing: bool = False):
        """The entry and replace target a new edit may keep: only this character's."""

        model = self._current_model()
        if self._clip_edit_target and getattr(self, "_clip_edit_model", "") == model:
            return self._clip_edit_entry, self._clip_edit_target
        if not fallback_to_playing:
            return None, ""
        pb = getattr(self, "_playback_entry", None)
        pb_path = str(getattr(pb, "path", "") or "")
        if pb is not None and pb_path.startswith("character/") and (not model or f"/{model.lower()}/" in pb_path.lower()):
            return pb, pb_path
        combat_tl = self.__dict__.get("_combat_timeline")
        tracks = combat_tl.tracks() if combat_tl is not None else None
        if tracks is not None and tracks.clip:
            norm = tracks.clip.replace("\\", "/").lstrip("/")
            target = norm if norm.lower().startswith("character/") else f"character/motion/{norm}"
            if not model or f"/{model.lower()}/" in target.lower():
                return None, target
        return None, ""

    def _init_animation_editor(self) -> None:
        """Wire the tab to the window once both exist: bone picking follows the open tab."""

        self._lower.currentChanged.connect(lambda _index: self._on_animation_editor_tab_changed())
        self._viewport.bone_clicked.connect(self._on_bone_clicked)
        self._viewport.bone_rotated.connect(self._on_bone_gizmo_rotated)
        self._viewport.bone_moved.connect(self._on_bone_gizmo_moved)
        self._viewport.root_handle_dragged.connect(self._on_root_handle_dragged)
        self._viewport.reach_handle_dragged.connect(self._on_reach_handle_dragged)
        self._viewport.drag_finished.connect(self._on_viewport_drag_finished)

    def _on_animation_editor_tab_changed(self) -> None:
        from .layout_util import is_current_page

        self._sync_bone_picking()
        if is_current_page(self._built_attr("_animation_editor_page")):
            self._on_editor_frame()

    def _on_timeline_scrub_state_changed(self, active: bool) -> None:
        viewport = getattr(self, "_viewport", None)
        if viewport is None:
            return
        playing = bool(getattr(getattr(self, "_playback", None), "playing", False))
        viewport.set_moving(bool(active or playing))

    def _sync_bone_picking(self) -> None:
        from .layout_util import is_current_page

        viewport = getattr(self, "_viewport", None)
        if viewport is None:
            return
        on = (getattr(self, "_clip_edit", None) is not None
              and is_current_page(self._built_attr("_animation_editor_page")))
        viewport.set_bone_picking(on)
        mode = self._pose_gizmo_switch.value() if (on and self._tab_built("edit")) else "off"
        viewport.set_bone_gizmo_mode(mode)
        if on:
            viewport.set_picked_bone(self._pose_bone_box.currentText())
            self._show_edited_bone()
            self._refresh_motion_visuals()
        else:
            viewport.clear_motion_paths()

    def _on_pose_gizmo_mode_changed(self, mode: str) -> None:
        viewport = getattr(self, "_viewport", None)
        if viewport is not None and getattr(self, "_clip_edit", None) is not None:
            viewport.set_bone_gizmo_mode(mode)

    def _bone_world_matrix(self, bone_or_index: object):
        session = getattr(self, "_session", None)
        idx = getattr(bone_or_index, "index", bone_or_index)
        if not isinstance(idx, int) or idx < 0:
            return (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0)
        matrices = getattr(session, "pose_matrices", None)
        if matrices and idx < len(matrices) and matrices[idx] and len(matrices[idx]) >= 15:
            return matrices[idx]
        hierarchy = getattr(session, "hierarchy", None)
        hbones = getattr(hierarchy, "bones", None) or ()
        if idx < len(hbones):
            bm = getattr(hbones[idx], "bind_matrix", None)
            if bm and len(bm) >= 15:
                return bm
        bm = getattr(bone_or_index, "bind_matrix", None)
        if bm and len(bm) >= 15:
            return bm
        return (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0)

    def _on_bone_gizmo_rotated(self, bone_name: str, wx: float, wy: float, wz: float, degrees: float) -> None:
        from tools.paa_motion.edit import PoseKey, pose_offset
        from tools.paa_motion.pose import IDENTITY_QUAT, quat_multiply, quat_normalize

        edit, skeleton = self._clip_edit, self._editor_skeleton()
        if edit is None or skeleton is None or abs(degrees) < 1e-6:
            return
        bone = next((b for b in skeleton.bones if b.name == bone_name), None)
        if bone is None:
            return
        m = self._bone_world_matrix(bone)

        rx, ry, rz = _unit_basis(m)
        lx = wx * rx[0] + wy * rx[1] + wz * rx[2]
        ly = wx * ry[0] + wy * ry[1] + wz * ry[2]
        lz = wx * rz[0] + wy * rz[1] + wz * rz[2]
        ll = math.sqrt(lx * lx + ly * ly + lz * lz)
        if ll < 1e-9:
            return
        lx, ly, lz = lx / ll, ly / ll, lz / ll
        half = math.radians(degrees) * 0.5
        s = math.sin(half)
        dq = (lx * s, ly * s, lz * s, math.cos(half))
        frame = self._key_frame()
        track = edit.pose_track(bone.name_hash)
        cur_rot, cur_trans = pose_offset(track, frame) if (track is not None and track.keys) else (IDENTITY_QUAT, (0.0, 0.0, 0.0))
        new_rot = quat_normalize(quat_multiply(cur_rot, dq))
        if self._pose_bone_box.currentText() != bone_name:
            idx = self._pose_bone_box.findText(bone_name)
            if idx >= 0:
                self._pose_bone_box.setCurrentIndex(idx)
        self._clip_edit_dragging = True
        try:
            self._set_clip_edit(edit.with_pose_key(bone.name_hash, PoseKey(frame, new_rot, cur_trans)))
        finally:
            self._clip_edit_dragging = False

    def _on_bone_gizmo_moved(self, bone_name: str, dx: float, dy: float, dz: float) -> None:
        from tools.paa_motion.edit import PoseKey, pose_offset
        from tools.paa_motion.pose import IDENTITY_QUAT, bind_transform, matrix_multiply, matrix_of

        edit, skeleton = self._clip_edit, self._editor_skeleton()
        if edit is None or skeleton is None:
            return
        bone = next((b for b in skeleton.bones if b.name == bone_name), None)
        if bone is None:
            return
        if bone.parent_index >= 0:
            bind_world = matrix_multiply(matrix_of(bind_transform(bone)), self._bone_world_matrix(bone.parent_index))
        else:
            bind_world = matrix_of(bind_transform(bone))

        rx, ry, rz = _unit_basis(bind_world)
        dlx = dx * rx[0] + dy * rx[1] + dz * rx[2]
        dly = dx * ry[0] + dy * ry[1] + dz * ry[2]
        dlz = dx * rz[0] + dy * rz[1] + dz * rz[2]
        frame = self._key_frame()
        track = edit.pose_track(bone.name_hash)
        cur_rot, cur_trans = pose_offset(track, frame) if (track is not None and track.keys) else (IDENTITY_QUAT, (0.0, 0.0, 0.0))
        new_trans = (cur_trans[0] + dlx, cur_trans[1] + dly, cur_trans[2] + dlz)
        if self._pose_bone_box.currentText() != bone_name:
            idx = self._pose_bone_box.findText(bone_name)
            if idx >= 0:
                self._pose_bone_box.setCurrentIndex(idx)
        self._clip_edit_dragging = True
        try:
            self._set_clip_edit(edit.with_pose_key(bone.name_hash, PoseKey(frame, cur_rot, new_trans)))
        finally:
            self._clip_edit_dragging = False

    def _on_bone_clicked(self, name: str) -> None:
        """A joint clicked in the view: pose that bone, and reach with it if it is a hand or foot."""

        index = self._pose_bone_box.findText(name)
        if index >= 0:
            self._pose_bone_box.setCurrentIndex(index)
        skeleton = self._editor_skeleton()
        bone = next((b for b in getattr(skeleton, "bones", ()) or () if b.name == name), None)
        if bone is not None:
            reach = self._reach_end_box.findData(bone.name_hash)
            if reach >= 0:
                self._reach_end_box.setCurrentIndex(reach)

    def _set_clip_edit(self, edit, *, record: bool = True) -> None:
        if self._clip_edit is None or edit == self._clip_edit:
            return
        if record and getattr(self, "_clip_edit_dragging", False):
            if getattr(self, "_clip_edit_drag_start", None) is None:
                self._clip_edit_drag_start = self._clip_edit
            record = False
        if record:
            self._clip_edit_redo.clear()
            self._clip_edit_undo.append(self._clip_edit)
            del self._clip_edit_undo[:-200]
            record_ctx = getattr(self, "_record_undo_context", None)
            if callable(record_ctx):
                record_ctx("animation")
        self._clip_edit = edit
        self._clip_edit_timer.start()
        self._refresh_clip_edit_controls()

    def _on_viewport_drag_finished(self) -> None:
        self._clip_edit_dragging = False
        start = getattr(self, "_clip_edit_drag_start", None)
        self._clip_edit_drag_start = None
        if start is None or self._clip_edit is None or self._clip_edit == start:
            return
        self._clip_edit_redo.clear()
        self._clip_edit_undo.append(start)
        del self._clip_edit_undo[:-200]
        record_ctx = getattr(self, "_record_undo_context", None)
        if callable(record_ctx):
            record_ctx("animation")
        self._refresh_clip_edit_controls()

    def _stop_animation_editor(self) -> None:
        """Called by the window's close: no render, read or import outlives it."""

        timer = getattr(self, "_clip_edit_timer", None)
        if timer is not None:
            timer.stop()
        bridge_timer = getattr(self, "_bridge_poll_timer", None)
        if bridge_timer is not None:
            bridge_timer.stop()
        ctrl = getattr(self, "_bridge_anim_controller", None)
        if ctrl is not None:
            ctrl.close()
        stop_live = getattr(self, "_stop_live_mocap", None)
        if callable(stop_live):
            stop_live(hide_panel=False, restore_pose=False)
        self._clip_edit_pending = None
        for name in ("_clip_edit_task", "_splice_task", "_join_task", "_import_task", "_facial_task", "_retarget_rig_task"):
            task = getattr(self, name, None)
            if task is not None:
                task.shutdown()

    def _undo_clip_edit(self) -> None:
        self._clip_edit_dragging = False
        self._clip_edit_drag_start = None
        if self._clip_edit_undo:
            self._clip_edit_redo.append(self._clip_edit)
            self._set_clip_edit(self._clip_edit_undo.pop(), record=False)

    def _redo_clip_edit(self) -> None:
        self._clip_edit_dragging = False
        self._clip_edit_drag_start = None
        if self._clip_edit_redo:
            self._clip_edit_undo.append(self._clip_edit)
            self._set_clip_edit(self._clip_edit_redo.pop(), record=False)

    def _reset_clip_edit(self) -> None:
        if self._clip_edit is not None and not self._clip_edit.is_identity:
            from tools.paa_motion.edit import ClipEdit

            self._set_clip_edit(ClipEdit(self._clip_edit.base))

    # ── starting points ─────────────────────────────────────────────

    def _start_clip_edit(self) -> None:
        if not self._playback.loaded:
            self.statusBar().showMessage(
                "Play an animation in Moves first, then edit it here.")
            return
        if not self._confirm_replace_edit():
            return
        entry = getattr(self, "_playback_entry", None)
        clip = self._playback.clip
        if self._clip_edit is not None and clip is self._clip_edit_rendered:
            # What plays is this edit, so its own starting point, file and target stay. The clip
            # last played from the game can be another one.
            self._begin_clip_edit(self._clip_edit.base, self._clip_edit_label, self._clip_edit_entry,
                                  self._clip_edit_target, from_game=self._clip_edit_from_game)
            return
        target = entry.path if entry is not None and entry.path.startswith("character/") else ""
        self._begin_clip_edit(clip, self._playback.label, entry, target, from_game=bool(target))

    def _confirm_replace_edit(self) -> bool:
        """True when there is no unsaved edit, or the animator agrees to replace it."""

        if not self._has_unsaved_clip_edit():
            return True
        return QMessageBox.question(
            self, "Edit animation",
            "Start over? The edits so far are lost unless you added them to your mod.",
        ) == QMessageBox.Yes

    def _on_clip_edit_picker_search(self, _text: str = "") -> None:
        if not getattr(self, "_clip_index_started", False):
            self._when_clips_ready("clip_editor_picker", self._refresh_clip_edit_picker)
        self._refresh_clip_edit_picker()

    def _on_secondary_clip_search(self, _text: str = "") -> None:
        if not getattr(self, "_clip_index_started", False):
            self._when_clips_ready("clip_editor_picker", self._refresh_clip_edit_picker)
            return
        self._refresh_secondary_clip_combos()

    def _refresh_secondary_clip_combos(self) -> None:
        if "_splice_clip_search" not in self.__dict__ or "_join_clip_search" not in self.__dict__:
            return
        index = getattr(self, "_clip_index", None)
        pairs = (
            (self._splice_clip_search, self._splice_clip_combo),
            (self._join_clip_search, self._join_clip_combo),
        )
        if index is None:
            for _search, combo in pairs:
                combo.clear()
            return
        from .clip_names import trimmed
        from .clips import ANY

        rig = ANY
        session = getattr(self, "_session", None)
        if session is not None:
            for candidate in index.rigs():
                if candidate.endswith("/" + session.model):
                    rig = candidate
                    break
        for search, combo in pairs:
            found, _total = index.filter(
                rig=rig,
                category=ANY,
                text=search.text(),
                include_lod=False,
                limit=60,
            )
            combo.blockSignals(True)
            combo.clear()
            for entry in found:
                combo.addItem(f"{trimmed(entry.name)} [{entry.category}]", entry)
            combo.blockSignals(False)
        if "_facial_clip_combo" in self.__dict__:
            # The expressions come first, then the lip movement of spoken lines, which outnumbers
            # everything else by far.
            text = self._facial_clip_search.text()
            facial = []
            for folder in ("/99_facial/", "/99_autofacial/", "/99_arfacial/"):
                if len(facial) < 60:
                    found, _total = index.filter(rig=rig, category=ANY, text=f"{text} {folder}",
                                                 include_lod=False, limit=60 - len(facial))
                    facial += found
            self._facial_clip_combo.blockSignals(True)
            self._facial_clip_combo.clear()
            for entry in facial:
                self._facial_clip_combo.addItem(f"{trimmed(entry.name)} [{entry.category}]", entry)
            self._facial_clip_combo.blockSignals(False)

    def _refresh_clip_edit_picker(self) -> None:
        if not self._tab_built("edit"):
            return
        index = getattr(self, "_clip_index", None)
        if not getattr(self, "clip_index_ready", False) or index is None:
            self._clip_edit_picker_combo.clear()
            self._clip_edit_picker_load_button.setEnabled(False)
            self._clip_edit_picker_status.setText(
                "Type to index clips or pick a move in Moves & Animation > Moves."
                if not getattr(self, "_clip_index_started", False)
                else "Indexing animation clips…"
            )
            self._clip_edit_picker_status.setVisible(True)
            self._refresh_secondary_clip_combos()
            return
        from .clip_names import trimmed
        from .clips import ANY

        rig = ANY
        session = getattr(self, "_session", None)
        if session is not None:
            for candidate in index.rigs():
                if candidate.endswith("/" + session.model):
                    rig = candidate
                    break
        found, total = index.filter(
            rig=rig,
            category=ANY,
            text=self._clip_edit_picker_search.text(),
            include_lod=False,
            limit=80,
        )
        self._clip_edit_picker_combo.blockSignals(True)
        self._clip_edit_picker_combo.clear()
        for entry in found:
            self._clip_edit_picker_combo.addItem(f"{trimmed(entry.name)} [{entry.category}]", entry)
        self._clip_edit_picker_combo.blockSignals(False)
        self._clip_edit_picker_load_button.setEnabled(bool(found))
        self._clip_edit_picker_status.setText(
            f"Showing {len(found)} of {total} clips for {rig.rsplit('/', 1)[-1] if rig != ANY else 'all rigs'}."
            if found else "No clips match that filter."
        )
        self._clip_edit_picker_status.setVisible(True)
        self._refresh_secondary_clip_combos()

    def _open_mocap_studio(self) -> None:
        from tools.paa_motion.retarget import is_humanoid_skeleton

        stop_live = getattr(self, "_stop_live_mocap", None)
        if callable(stop_live):
            stop_live(hide_panel=False, restore_pose=True)
        skeleton = self._editor_skeleton()
        ok, reason = is_humanoid_skeleton(skeleton)
        if not ok:
            QMessageBox.warning(self, translate_active_ui_text("Motion Capture Studio"), reason)
            return
        from .mocap_studio_dialog import MocapStudioDialog

        template = self._clip_edit.base if self._clip_edit is not None else (
            self._playback.clip if self._playback.loaded else None
        )
        dlg = MocapStudioDialog(
            skeleton,
            template=template,
            base_clip=template,
            parent=self,
        )
        if dlg.exec() == dlg.DialogCode.Accepted and dlg.result_clip is not None:
            self._apply_mocap_result(
                dlg.result_clip,
                dlg.result_label,
                dlg.result_cleanup,
                raw_clip=dlg.result_raw_clip,
            )

    def _open_mocap_import(self) -> None:
        skeleton = self._editor_skeleton()
        if skeleton is None or not getattr(skeleton, "bones", ()):
            QMessageBox.warning(
                self,
                translate_active_ui_text("Import Mocap Animation (Experimental)"),
                translate_active_ui_text("Load a character first before importing motion capture."),
            )
            return
        from .mocap_import_dialog import MocapImportDialog

        template = self._clip_edit.base if self._clip_edit is not None else (
            self._playback.clip if self._playback.loaded else None
        )
        dlg = MocapImportDialog(
            skeleton,
            template=template,
            base_clip=template,
            parent=self,
        )
        if dlg.exec() == dlg.DialogCode.Accepted and dlg.result_clip is not None:
            self._apply_mocap_result(
                dlg.result_clip,
                dlg.result_label,
                dlg.result_cleanup,
                raw_clip=dlg.result_raw_clip,
            )

    def _apply_mocap_result(self, clip, label: str, cleanup_options=None, *, raw_clip=None) -> None:
        if not self._confirm_replace_edit():
            return
        if self._clip_edit is not None and getattr(self, "_clip_edit_from_game", False):
            base_clip = self._clip_edit.base
        elif getattr(self, "_mocap_base_clip", None) is not None:
            base_clip = self._mocap_base_clip
        else:
            base_clip = self._playback.clip if self._playback.loaded else None
        self._mocap_raw_clip = raw_clip or clip
        self._mocap_base_clip = base_clip
        self._mocap_cleanup_opts = cleanup_options
        if cleanup_options is not None and "_mocap_smooth_slider" in self.__dict__:
            self._clip_edit_syncing = True
            self._mocap_smooth_slider.setValue(int(round(cleanup_options.smoothing * 100)))
            self._mocap_in_place_box.setChecked(cleanup_options.in_place)
            self._mocap_upper_body_box.setChecked(cleanup_options.upper_body_only)
            self._mocap_preserve_grip_box.setChecked(cleanup_options.preserve_weapon_grip)
            self._mocap_foot_lock_box.setChecked(cleanup_options.foot_ground_lock)
            self._mocap_fit_contacts_box.setChecked(bool(getattr(cleanup_options, "fit_contacts", False)))
            self._mocap_joint_limits_box.setChecked(bool(getattr(cleanup_options, "enforce_joint_limits", False)))
            self._mocap_loop_spin.setValue(int(cleanup_options.loop_blend_frames))
            self._clip_edit_syncing = False
        if "_mocap_cleanup_widget" in self.__dict__:
            self._mocap_cleanup_widget.setVisible(True)

        entry, kept_target = self._kept_target(fallback_to_playing=True)
        self._mocap_applying = True
        try:
            self._begin_clip_edit(clip, label or "mocap_clip", entry, kept_target, from_game=False)
        finally:
            self._mocap_applying = False

        # Default to "This move only (custom .paa)" when a chart move is active.
        if (
            "_clip_edit_scope_combo" in self.__dict__
            and str(getattr(self, "_combat_path", "") or "")
            and "_combat_timeline" in self.__dict__
            and self._combat_timeline.tracks() is not None
        ):
            self._clip_edit_combat_target = (
                str(self._combat_path),
                int(self._combat_timeline.tracks().animation),
            )
            idx = self._clip_edit_scope_combo.findData("move_only")
            if idx >= 0:
                self._clip_edit_scope_combo.setCurrentIndex(idx)
        check_sync = getattr(self, "_check_duration_sync", None)
        if callable(check_sync):
            check_sync()

    def _reapply_mocap_cleanup(self, *_args) -> None:
        if self._clip_edit_syncing or getattr(self, "_mocap_raw_clip", None) is None:
            return
        skeleton = self._editor_skeleton()
        if skeleton is None:
            return
        from tools.paa_motion.mocap_cleanup import MocapCleanupOptions, apply_mocap_cleanup

        prev = getattr(self, "_mocap_cleanup_opts", None)
        opts = MocapCleanupOptions(
            smoothing=self._mocap_smooth_slider.value() / 100.0,
            in_place=self._mocap_in_place_box.isChecked(),
            upper_body_only=self._mocap_upper_body_box.isChecked(),
            preserve_weapon_grip=self._mocap_preserve_grip_box.isChecked(),
            foot_ground_lock=self._mocap_foot_lock_box.isChecked(),
            loop_blend_frames=self._mocap_loop_spin.value(),
            mirror=bool(getattr(prev, "mirror", False)),
            speed=float(getattr(prev, "speed", 1.0) or 1.0),
            fit_contacts=self._mocap_fit_contacts_box.isChecked(),
            body_clearance=self._mocap_fit_contacts_box.isChecked(),
            enforce_joint_limits=self._mocap_joint_limits_box.isChecked(),
        )
        self._mocap_cleanup_opts = opts
        try:
            cleaned = apply_mocap_cleanup(
                self._mocap_raw_clip,
                skeleton,
                opts,
                base_clip=self._mocap_base_clip,
            )
        except (ValueError, KeyError, IndexError) as exc:
            self._clip_edit_status.setText(_explain(str(exc)))
            return
        if self._clip_edit is not None:
            from dataclasses import replace

            self._set_clip_edit(replace(self._clip_edit, base=cleaned))

    def _start_blank_clip(self) -> None:
        from tools.paa_motion.edit import EditError, blank_clip

        if not self._confirm_replace_edit():
            return
        skeleton = self._editor_skeleton()
        template = self._clip_edit.base if self._clip_edit is not None else (
            self._playback.clip if self._playback.loaded else None
        )
        try:
            base = blank_clip(skeleton, length=self._new_length.value(), template=template)
        except EditError as exc:
            QMessageBox.warning(self, "New animation", _explain(str(exc)))
            return
        _entry, target = self._kept_target()
        self._begin_clip_edit(base, translate_active_ui_text("New blank animation"),
                              getattr(self, "_playback_entry", None), target, from_game=False)

    def _load_picked_clip_for_edit(self) -> None:
        if not getattr(self, "clip_index_ready", False) or getattr(self, "_clip_index", None) is None:
            self._when_clips_ready("clip_editor_picker", self._load_picked_clip_for_edit)
            return
        entry = self._clip_edit_picker_combo.currentData()
        if entry is None:
            return
        if not self._confirm_replace_edit():
            return
        self._clip_edit_autoload_entry = entry
        self._play_clip_entry(entry, autoplay=False)

    def _start_from_pose(self) -> None:
        from tools.paa_motion.edit import hold_pose

        if not self._confirm_replace_edit():
            return
        if not self._playback.loaded:
            self.statusBar().showMessage(
                "Play an animation first; its pose on screen is where the new one starts.")
            return
        from tools.paa_motion.edit import EditError

        seconds = self._playback.frame / 30.0
        try:
            base = hold_pose(self._playback.clip, seconds, length=self._new_length.value(),
                             skeleton=self._editor_skeleton())
        except EditError as exc:
            QMessageBox.warning(self, "Edit animation", _explain(str(exc)))
            return
        label = translate_active_ui_text(f"New animation from {self._playback.label}")
        _entry, target = self._kept_target()
        self._begin_clip_edit(base, label, getattr(self, "_playback_entry", None), target)

    def _import_from_blender(self) -> None:
        from tools.paa_motion.gltf_import import GltfImportError, import_animation

        skeleton = self._editor_skeleton()
        template = self._clip_edit.base if self._clip_edit is not None else (
            self._playback.clip if self._playback.loaded else None)
        if skeleton is None or template is None:
            self.statusBar().showMessage(
                "Play the animation the file was made from first, so its settings can be kept.")
            return
        if not self._confirm_replace_edit():
            return
        path, _filter = QFileDialog.getOpenFileName(
            self, "Import an animation from Blender", "", "glTF (*.glb *.gltf)")
        if not path:
            return
        from .background import LatestTask

        if getattr(self, "_import_task", None) is None:
            self._import_task = LatestTask(self)
            self._import_task.setObjectName("animation_import")
            self._import_task.ready.connect(self._blender_imported)

        def work(cancelled, _progress):
            try:
                return path, import_animation(path, skeleton, template, should_stop=cancelled)
            except (GltfImportError, OSError, ValueError, KeyError, IndexError) as exc:
                return path, exc

        self._clip_edit_status.setText(translate_active_ui_text("Reading the Blender file…"))
        self._import_task.submit(work)

    def _blender_imported(self, value, error) -> None:
        if error or value is None:
            if error:
                QMessageBox.warning(self, "Import from Blender", _explain(error))
            return
        path, report = value
        if isinstance(report, Exception):
            QMessageBox.warning(self, "Import from Blender", _explain(str(report)))
            return
        label = report.animation or path.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        self._begin_clip_edit(report.clip, label, *self._kept_target())
        note = translate_active_ui_text(
            f"Imported {len(report.matched)} animated bone(s), {report.seconds:.2f} s.")
        if report.unmatched:
            note += " " + translate_active_ui_text(
                f"Not on this character, so left out: {', '.join(report.unmatched[:6])}")
        self._clip_edit_status.setText(note)

    def _export_for_blender(self) -> None:
        if self._clip_edit is not None and self._clip_edit_rendered_for is not self._clip_edit:
            self._when_rendered(self._run_export_for_blender)
            return
        self._run_export_for_blender()

    def _run_export_for_blender(self) -> None:
        from tools.paa_motion.gltf import write_glb

        clip = self._clip_edit_rendered or (self._playback.clip if self._playback.loaded else None)
        skeleton = self._editor_skeleton()
        if clip is None or skeleton is None:
            self.statusBar().showMessage("Play or edit an animation first.")
            return
        name = _file_stem(self._clip_edit_label or self._playback.label).replace(" ", "_")
        path, _filter = QFileDialog.getSaveFileName(
            self, "Export for Blender", f"{name}.glb", "glTF binary (*.glb)")
        if not path:
            return
        from pathlib import Path

        from cdmw.core.protected_roots import ProtectedGameFolderWrite, check_writable

        try:
            check_writable(Path(path))
            write_glb(path, skeleton, clip, name=name, armature=True)
        except (ProtectedGameFolderWrite, OSError, ValueError) as exc:
            QMessageBox.warning(self, "Export for Blender", str(exc))
            return
        self.statusBar().showMessage(f"Wrote {path}")

    # ── 1-click Blender Bridge for animation clips ──────────────────

    def _ensure_animation_bridge_controller(self):
        ctrl = getattr(self, "_bridge_anim_controller", None)
        if ctrl is None:
            from cdmw.services.blender_bridge.animation_controller import AnimationBlenderBridgeController

            ctrl = AnimationBlenderBridgeController()
            self._bridge_anim_controller = ctrl
        return ctrl

    def _sync_bridge_buttons(self) -> None:
        if not self._tab_built("edit"):
            return
        ctrl = getattr(self, "_bridge_anim_controller", None)
        waiting = bool(ctrl is not None and ctrl.has_pending_return())
        self._bridge_apply_blender_button.setEnabled(waiting)
        self._bridge_apply_blender_button.setVisible(waiting)

    def _edit_clip_in_blender(self) -> None:
        if self._clip_edit is not None and self._clip_edit_rendered_for is not self._clip_edit:
            self._when_rendered(self._run_edit_clip_in_blender)
            return
        self._run_edit_clip_in_blender()

    def _run_edit_clip_in_blender(self) -> None:
        from cdmw.services.blender_bridge.animation_controller import BlenderBridgeAnimationError
        from cdmw.ui.new_item.blender_setting import blender_for_fbx, prompt_for_blender_executable

        clip = self._clip_edit_rendered or (self._playback.clip if self._playback.loaded else None)
        skeleton = self._editor_skeleton()
        if clip is None or skeleton is None:
            self.statusBar().showMessage(translate_active_ui_text("Play or edit an animation first."))
            return
        blender = blender_for_fbx() or prompt_for_blender_executable(self)
        if not blender:
            self._bridge_blender_status.setText(translate_active_ui_text("Blender executable not chosen."))
            self._bridge_blender_status.setVisible(True)
            return
        name = _file_stem(self._clip_edit_label or self._playback.label).replace(" ", "_")
        ctrl = self._ensure_animation_bridge_controller()
        self._bridge_anim_model = self._current_model()
        # Sent straight from Moves, without an edit, the clip goes back over the one that plays.
        sent = (self._clip_edit.base if self._clip_edit is not None else clip,
                self._kept_target(fallback_to_playing=self._clip_edit is None))
        try:
            ctrl.edit_clip_in_blender(clip, skeleton, blender=blender, clip_name=name)
        except (BlenderBridgeAnimationError, OSError, ValueError) as exc:
            QMessageBox.warning(self, "Edit in Blender", str(exc))
            self._bridge_blender_status.setText(str(exc))
            self._bridge_blender_status.setVisible(True)
            return
        # Another clip may be playing by the time this one comes back.
        self._bridge_sent_clip = sent
        self._bridge_blender_status.setText(ctrl.message)
        self._bridge_blender_status.setVisible(bool(ctrl.message))
        self._bridge_poll_timer.start()
        self._sync_bridge_buttons()

    def _poll_animation_bridge(self) -> None:
        ctrl = getattr(self, "_bridge_anim_controller", None)
        if ctrl is None:
            self._bridge_poll_timer.stop()
            return
        try:
            events = ctrl.poll()
        except OSError:  # a file held up for a moment; the next round reads it
            return
        summary = ctrl.state_summary()
        if events or summary["message"]:
            self._bridge_blender_status.setText(summary["message"])
            self._bridge_blender_status.setVisible(bool(summary["message"]))
        self._sync_bridge_buttons()
        if summary["state"] in {"none", "closed", "blender_closed"}:
            self._bridge_poll_timer.stop()

    def _apply_clip_from_blender(self) -> None:
        from cdmw.services.blender_bridge.animation_controller import BlenderBridgeAnimationError

        ctrl = getattr(self, "_bridge_anim_controller", None)
        skeleton = self._editor_skeleton()
        template, target = self._bridge_sent_clip or (None, None)
        if ctrl is None or skeleton is None or template is None:
            self.statusBar().showMessage(
                translate_active_ui_text("Nothing came back from Blender yet. Click Edit in Blender first.")
            )
            return
        if not self._confirm_replace_edit():
            return
        try:
            report = ctrl.apply_returned_animation(skeleton, template)
        except BlenderBridgeAnimationError as exc:
            QMessageBox.warning(self, "Apply from Blender", _explain(str(exc)))
            self._bridge_blender_status.setText(str(exc))
            self._bridge_blender_status.setVisible(True)
            self._sync_bridge_buttons()
            return
        label = report.animation or self._clip_edit_label or "blender_edit"
        self._begin_clip_edit(report.clip, label, *target)
        note = translate_active_ui_text(
            f"Imported {len(report.matched)} animated bone(s), {report.seconds:.2f} s."
        )
        self._clip_edit_status.setText(note)
        self._bridge_blender_status.setText(ctrl.message)
        self._bridge_blender_status.setVisible(bool(ctrl.message))
        self._sync_bridge_buttons()

    def apply_blender_hub_animation(
        self,
        glb_path: str,
        *,
        clip_name: str = "",
        source_path: str = "",
        skeleton_path: str = "",
        on_complete=None,
    ) -> str:
        """Apply an animation sent from Blender via the CDMW Hub into Clip Editor."""

        from pathlib import Path
        from tools.paa_motion import parse_paa
        from tools.paa_motion.gltf_import import GltfImportError, import_animation

        def _finish(ok: bool, message: str) -> str:
            if callable(on_complete):
                on_complete(ok, message)
            return "" if ok else message

        show_animate = getattr(self, "show_animate_page", None)
        if callable(show_animate):
            show_animate()

        if getattr(self, "_session", None) is None and getattr(self, "_model_loading", False):
            self._pending_blender_hub_animation = {
                "glb_path": glb_path,
                "clip_name": clip_name,
                "source_path": source_path,
                "skeleton_path": skeleton_path,
                "on_complete": on_complete,
            }
            return ""

        def _read_path_bytes(raw_path: str) -> bytes:
            clean = str(raw_path or "").replace("\\", "/").strip("/")
            if not clean:
                return b""
            for reader_name in ("_archive_bytes", "_archive_or_baseline"):
                reader = getattr(self, reader_name, None)
                if callable(reader):
                    try:
                        data = reader(clean)
                        if data:
                            return bytes(data)
                    except Exception:  # noqa: BLE001
                        pass
            services = getattr(self, "_motion_services", None)
            read_svc = getattr(services, "read_file", None)
            if callable(read_svc):
                try:
                    data = read_svc(clean)()
                    if data:
                        return bytes(data)
                except Exception:  # noqa: BLE001
                    pass
            resident = getattr(self, "_resident_source", None)
            read_member = getattr(resident, "read", None)
            if callable(read_member):
                try:
                    data = read_member(clean)
                    if data:
                        return bytes(data)
                except Exception:  # noqa: BLE001
                    pass
            open_cat = getattr(resident, "open", None)
            if callable(open_cat):
                try:
                    catalogue = open_cat(lambda: False)
                    entry_fn = getattr(catalogue, "entry_for_path", None) if catalogue is not None else None
                    entry = entry_fn(clean) if callable(entry_fn) else None
                    if entry is not None:
                        from cdmw.services.archive_read_service import read_archive_entry_data

                        data = read_archive_entry_data(entry)[0]
                        if data:
                            return bytes(data)
                except Exception:  # noqa: BLE001
                    pass
            candidate = Path(str(raw_path or ""))
            if candidate.is_file():
                return candidate.read_bytes()
            return b""

        skeleton = self._editor_skeleton()
        other_rig = False
        if skeleton_path:
            skel_bytes = _read_path_bytes(skeleton_path)
            if skel_bytes:
                try:
                    from cdmw.modding.skeleton_parser import parse_pab

                    own = parse_pab(skel_bytes, skeleton_path)
                except Exception:  # noqa: BLE001
                    own = None
                # The file was written on its own skeleton. Read on the open character's, every
                # bone that rests differently there would come back bent.
                if own is not None and getattr(own, "bones", ()) and not _same_rest_pose(own, skeleton):
                    other_rig, skeleton = skeleton is not None, own

        template = None
        if source_path:
            paa_bytes = _read_path_bytes(source_path)
            if paa_bytes:
                try:
                    template = parse_paa(paa_bytes, name=clip_name or Path(source_path).stem)
                except Exception:  # noqa: BLE001
                    template = None
        if template is None:
            template = self._clip_edit.base if self._clip_edit is not None else (
                self._playback.clip if self._playback.loaded else None
            )

        if skeleton is None or template is None:
            reason = translate_active_ui_text(
                "Load the matching character/animation first so Clip Editor has a skeleton and template clip."
            )
            self.statusBar().showMessage(reason)
            return _finish(False, reason)

        try:
            report = import_animation(glb_path, skeleton, template)
        except (GltfImportError, OSError, ValueError, KeyError, IndexError) as exc:
            reason = _explain(str(exc))
            if hasattr(self, "_bridge_blender_status"):
                self._bridge_blender_status.setText(reason)
                self._bridge_blender_status.setVisible(bool(reason))
            return _finish(False, reason)

        if not self._confirm_replace_edit():
            return _finish(False, translate_active_ui_text("Edit kept."))

        norm_source = str(source_path or "").replace("\\", "/").strip("/").lower()
        if norm_source.startswith("character/"):
            # It goes back over the animation Blender opened, not over the one being edited here.
            clip_index = getattr(self, "_clip_index", None)
            entry, target = (clip_index.find(norm_source) if clip_index is not None else None), norm_source
        else:
            entry, target = self._kept_target(fallback_to_playing=not norm_source)
        label = str(report.animation or clip_name or Path(glb_path).stem or "blender_edit")
        self._begin_clip_edit(report.clip, label, entry, target, from_game=False, skeleton=skeleton)
        note = translate_active_ui_text(
            f"Imported {len(report.matched)} animated bone(s), {report.seconds:.2f} s."
        )
        if other_rig:
            note += " " + translate_active_ui_text(
                "It was made for another character, so it will not look right on this one. "
                "The file itself is correct.")
        self._clip_edit_status.setText(note)
        if hasattr(self, "_bridge_blender_status"):
            self._bridge_blender_status.setText(note)
            self._bridge_blender_status.setVisible(bool(note))
        self._sync_bridge_buttons()
        return _finish(True, note)

    # ── layer controls ──────────────────────────────────────────────

    def _selected_bone_hash(self) -> int:
        return int(self._pose_bone_box.currentData() or 0)

    def _on_pose_bone_changed(self, _index: int) -> None:
        self._refresh_clip_edit_controls()
        self._show_edited_bone()
        viewport = getattr(self, "_viewport", None)
        if viewport is not None:
            viewport.set_picked_bone(self._pose_bone_box.currentText())

    def _on_pose_smooth_toggled(self, checked: bool) -> None:
        from dataclasses import replace

        edit, name_hash = self._clip_edit, self._selected_bone_hash()
        track = edit.pose_track(name_hash) if edit is not None else None
        if track is not None:
            self._set_clip_edit(edit._with_pose(replace(track, smooth=bool(checked))))

    def _on_pose_value_changed(self, _value: float) -> None:
        from tools.paa_motion.edit import PoseKey

        if self._clip_edit_syncing or self._clip_edit is None:
            return
        name_hash = self._selected_bone_hash()
        if not name_hash:
            return
        roll, pitch, yaw = (spin.value() for spin in self._pose_turn)
        quat = Quat.from_euler_degrees(roll, pitch, yaw)
        key = PoseKey(
            frame=self._key_frame(),
            rotation=(quat.x, quat.y, quat.z, quat.w),
            translation=tuple(spin.value() / 100.0 for spin in self._pose_move),
        )
        edit = self._clip_edit.with_pose_key(name_hash, key)
        track = edit.pose_track(name_hash)
        if track is not None and track.smooth != self._pose_smooth.isChecked():
            from dataclasses import replace

            edit = edit._with_pose(replace(track, smooth=self._pose_smooth.isChecked()))
        self._set_clip_edit(edit)

    def _remove_pose_key(self) -> None:
        if self._clip_edit is not None:
            self._set_clip_edit(self._clip_edit.without_pose_key(self._selected_bone_hash(),
                                                                 self._key_frame()))

    def _copy_pose_at_frame(self) -> None:
        from tools.paa_motion.edit import EditError, capture_pose_at

        edit, skeleton = self._clip_edit, self._editor_skeleton()
        if edit is None or skeleton is None:
            return
        frame = self._editor_frame()
        try:
            self._pose_clipboard = capture_pose_at(edit, skeleton, frame)
        except EditError as exc:
            self.statusBar().showMessage(_explain(str(exc)))
            return
        self._pose_paste_button.setEnabled(bool(self._pose_clipboard))
        self._clip_edit_status.setText(translate_active_ui_text(
            f"Copied pose at frame {frame} ({len(self._pose_clipboard)} bone(s))."))

    def _paste_pose_at_frame(self) -> None:
        from tools.paa_motion.edit import EditError, paste_pose_at

        edit, skeleton = self._clip_edit, self._editor_skeleton()
        if edit is None or skeleton is None or not self._pose_clipboard:
            return
        frame = self._key_frame()
        try:
            updated = paste_pose_at(edit, skeleton, frame, self._pose_clipboard)
        except EditError as exc:
            self.statusBar().showMessage(_explain(str(exc)))
            return
        self._set_clip_edit(updated)
        self._clip_edit_status.setText(translate_active_ui_text(
            f"Pasted pose as keys at frame {frame}."))

    def _mirror_pose_at_frame(self) -> None:
        from tools.paa_motion.edit import EditError, mirror_pose_at

        edit, skeleton = self._clip_edit, self._editor_skeleton()
        if edit is None or skeleton is None:
            return
        frame = self._key_frame()
        try:
            updated = mirror_pose_at(edit, skeleton, frame)
        except EditError as exc:
            self.statusBar().showMessage(_explain(str(exc)))
            return
        self._set_clip_edit(updated)
        self._clip_edit_status.setText(translate_active_ui_text(
            f"Mirrored pose left↔right at frame {frame}."))

    def _clear_pose_bone(self) -> None:
        from tools.paa_motion.edit import PoseTrack

        if self._clip_edit is not None:
            self._set_clip_edit(self._clip_edit._with_pose(PoseTrack(self._selected_bone_hash())))

    def _jump_to_pose_key(self, item) -> None:
        frame = item.data(Qt.UserRole)
        if frame is None or not self._playback.loaded:
            return
        self._stop_playback()
        self._playback.seek(float(frame))
        self._apply_playback_frame()

    # Reach

    def _selected_reach_end(self) -> int:
        return int(self._reach_end_box.currentData() or 0)

    def _reach_axes(self):
        from tools.paa_motion.edit import character_axes

        skeleton = self._editor_skeleton()
        if skeleton is None:
            return (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, -1.0)
        cached = getattr(self, "_reach_axes_cache", None)
        if cached is not None and cached[0] is skeleton:
            return cached[1]
        axes = character_axes(skeleton)
        self._reach_axes_cache = (skeleton, axes)
        return axes

    def _reach_offset_from_controls(self):
        left, up, forward = self._reach_axes()
        amounts = [spin.value() / 100.0 for spin in self._reach_move]
        return tuple(amounts[0] * left[i] + amounts[1] * up[i] + amounts[2] * forward[i]
                     for i in range(3))

    def _set_reach_key(self, *, pinned: Optional[bool] = None, offset=None,
                       weight: Optional[float] = None) -> None:
        from dataclasses import replace

        from tools.paa_motion.edit import ReachKey, reach_offset

        edit, end = self._clip_edit, self._selected_reach_end()
        if edit is None or not end:
            return
        frame = self._key_frame()
        track = edit.reach_track(end)
        here = next((k for k in track.keys if k.frame == frame), None) if track is not None else None
        if pinned is None:
            pinned = here.pinned if here is not None else (
                reach_offset(track, frame)[2] if track is not None else False)
        key = ReachKey(
            frame=frame,
            offset=self._reach_offset_from_controls() if offset is None else offset,
            pinned=bool(pinned),
            weight=self._reach_weight.value() / 100.0 if weight is None else weight,
        )
        edit = edit.with_reach_key(end, key)
        track = edit.reach_track(end)
        if track is not None:
            keep_angle = self._reach_keep_angle.isChecked()
            spine_give = self._reach_spine_give.value() / 100.0
            joint_limits = self._reach_joint_limits.isChecked()
            if (
                track.keep_angle != keep_angle
                or abs(track.spine_give - spine_give) > 1e-5
                or track.joint_limits != joint_limits
            ):
                edit = edit.with_reach(replace(
                    track,
                    keep_angle=keep_angle,
                    spine_give=spine_give,
                    joint_limits=joint_limits,
                ))
        self._set_clip_edit(edit)

    def _on_reach_value_changed(self, _value: float) -> None:
        if not self._clip_edit_syncing:
            self._set_reach_key()

    def _plant_reach(self) -> None:
        self._set_reach_key(pinned=True, weight=1.0)

    def _release_reach(self) -> None:
        # Full strength and no offset: the animation's own position. A strength of 0 looked the
        # same here, but the Strength box reads it back, so the next Plant copied the 0 and did
        # nothing.
        self._set_reach_key(pinned=False, offset=(0.0, 0.0, 0.0), weight=1.0)

    def _remove_reach_key(self) -> None:
        if self._clip_edit is not None:
            self._set_clip_edit(self._clip_edit.without_reach_key(self._selected_reach_end(),
                                                                  self._key_frame()))

    def _clear_reach(self) -> None:
        from tools.paa_motion.edit import ReachTrack

        if self._clip_edit is not None and self._selected_reach_end():
            self._set_clip_edit(self._clip_edit.with_reach(ReachTrack(self._selected_reach_end())))

    def _on_reach_angle_toggled(self, checked: bool) -> None:
        from dataclasses import replace

        edit, end = self._clip_edit, self._selected_reach_end()
        track = edit.reach_track(end) if edit is not None and end else None
        if track is not None and not self._clip_edit_syncing:
            self._set_clip_edit(edit.with_reach(replace(track, keep_angle=bool(checked))))

    def _on_reach_settings_changed(self, *_args) -> None:
        from dataclasses import replace

        edit, end = self._clip_edit, self._selected_reach_end()
        track = edit.reach_track(end) if edit is not None and end else None
        if track is not None and not self._clip_edit_syncing:
            self._set_clip_edit(edit.with_reach(replace(
                track,
                spine_give=self._reach_spine_give.value() / 100.0,
                joint_limits=self._reach_joint_limits.isChecked(),
            )))

    def _on_reach_end_changed(self, _index: int) -> None:
        self._refresh_clip_edit_controls()
        self._refresh_motion_visuals()

    # Join

    def _add_join(self) -> None:
        from .clips import read_clip
        from .playback import load_clip

        if self._clip_edit is None:
            return
        entry = self._join_clip_combo.currentData() if hasattr(self, "_join_clip_combo") else None
        if entry is None:
            listing = self._built_attr("_clip_list")
            item = listing.currentItem() if listing is not None else None
            entry = item.data(Qt.UserRole) if item is not None else None
        if entry is None:
            picker = self.__dict__.get("_clip_edit_picker_combo")
            if picker is not None:
                entry = picker.currentData()
        if entry is None:
            self.statusBar().showMessage(
                "Pick a follow-up animation in the clip dropdown or Moves > Raw .paa clips first.")
            return
        blend = self._join_blend.value()
        from .background import LatestTask

        if getattr(self, "_join_task", None) is None:
            self._join_task = LatestTask(self)
            self._join_task.setObjectName("animation_join_read")
            self._join_task.ready.connect(self._join_read)

        base = self._clip_edit.base

        def work(cancelled, _progress):
            data = read_clip(entry)
            return None if cancelled() else (entry, blend, load_clip(data, entry.name), base)

        self.statusBar().showMessage(f"Reading {entry.name}…")
        self._join_task.submit(work)

    def _join_read(self, value, error) -> None:
        from dataclasses import replace

        from tools.paa_motion.edit import Join
        from tools.paa_motion.format import FLAG_PACKED

        if error or value is None or self._clip_edit is None:
            if error:
                self.statusBar().showMessage(error)
            return
        self.statusBar().clearMessage()
        entry, blend, clip, base = value
        if base is not self._clip_edit.base:
            return  # a new edit started while the file was read
        if clip.flags & FLAG_PACKED or any(track.packed for track in clip.tracks):
            QMessageBox.warning(self, "Edit animation", _explain("distance (LOD) copy"))
            return
        join = Join(clip, blend, label=entry.name)
        self._set_retimed_edit(replace(self._clip_edit, joins=self._clip_edit.joins + (join,)))

    def _remove_join(self) -> None:
        from dataclasses import replace

        row = self._join_list.currentRow()
        if self._clip_edit is None or row < 0:
            return
        joins = list(self._clip_edit.joins)
        if row < len(joins):
            del joins[row]
            self._set_retimed_edit(replace(self._clip_edit, joins=tuple(joins)))

    def _move_join(self, delta: int) -> None:
        from dataclasses import replace

        row = self._join_list.currentRow()
        if self._clip_edit is None or row < 0:
            return
        joins = list(self._clip_edit.joins)
        target = row + int(delta)
        if not (0 <= target < len(joins)):
            return
        joins[row], joins[target] = joins[target], joins[row]
        self._set_retimed_edit(replace(self._clip_edit, joins=tuple(joins)))
        if target < self._join_list.count():
            self._join_list.setCurrentRow(target)
        self._sync_join_buttons()

    def _sync_join_buttons(self) -> None:
        row = self._join_list.currentRow()
        count = self._join_list.count()
        self._join_remove.setEnabled(0 <= row < count)
        self._join_move_up.setEnabled(0 < row < count)
        self._join_move_down.setEnabled(0 <= row < count - 1)

    def _set_retimed_edit(self, edit) -> None:
        """`edit` with its keys moved along, so each stays on the moment of motion it was on."""

        from tools.paa_motion.edit import remap_keys

        self._set_clip_edit(remap_keys(self._clip_edit, edit))

    # The key timeline

    def _seek_from_timeline(self, frame: float) -> None:
        if not self._playback.loaded:
            return
        self._stop_playback()
        self._playback.seek(float(frame))
        self._apply_playback_frame()

    def _lane_target(self, lane: str) -> tuple[str, int]:
        if lane == "pose":
            return "pose", self._selected_bone_hash()
        if lane == "reach":
            return "reach", self._selected_reach_end()
        if lane.startswith("pose:"):
            return "pose", int(lane.split(":", 1)[1])
        if lane.startswith("reach:"):
            return "reach", int(lane.split(":", 1)[1])
        return "", 0

    def _move_key_on_timeline(self, lane: str, frame: int, to: int) -> None:
        from dataclasses import replace

        edit = self._clip_edit
        if edit is None:
            return
        kind, target = self._lane_target(lane)
        if kind == "pose" and target:
            track = edit.pose_track(target)
            if track is not None:
                edit = edit._with_pose(replace(track, keys=_retimed_keys(track.keys, frame, to)))
        elif kind == "reach" and target:
            track = edit.reach_track(target)
            if track is not None:
                edit = edit.with_reach(replace(track, keys=_retimed_keys(track.keys, frame, to)))
        self._set_clip_edit(edit)
        self._seek_from_timeline(float(to))

    def _remove_key_on_timeline(self, lane: str, frame: int) -> None:
        edit = self._clip_edit
        if edit is None:
            return
        kind, target = self._lane_target(lane)
        if kind == "pose" and target:
            edit = edit.without_pose_key(target, frame)
        elif kind == "reach" and target:
            edit = edit.without_reach_key(target, frame)
        self._set_clip_edit(edit)

    def _refresh_timeline(self) -> None:
        edit = self._clip_edit
        timeline = self._key_timeline
        if edit is None:
            timeline.set_lanes(())
            timeline.set_bands(())
            timeline.set_length(0)
            return
        lanes = []
        skeleton = self._editor_skeleton()
        bone_names = {b.name_hash: b.name for b in getattr(skeleton, "bones", ()) or ()}
        selected_bone = self._selected_bone_hash()
        bone = self._pose_bone_box.currentText()
        if bone:
            track = edit.pose_track(selected_bone)
            lanes.append(Lane("pose", bone, tuple(k.frame for k in track.keys) if track else ()))
        for track in edit.pose:
            if track.name_hash == selected_bone or not track.keys:
                continue
            label = bone_names.get(track.name_hash, f"0x{track.name_hash:08X}")
            lanes.append(Lane(f"pose:{track.name_hash}", label, tuple(k.frame for k in track.keys)))
        end = self._selected_reach_end()
        limb_labels = {
            self._reach_end_box.itemData(i): self._reach_end_box.itemText(i)
            for i in range(self._reach_end_box.count())
        }
        if end:
            track = edit.reach_track(end)
            keys = track.keys if track is not None else ()
            lanes.append(Lane("reach", self._reach_end_box.currentText(),
                              tuple(k.frame for k in keys),
                              tuple(k.frame for k in keys if k.pinned)))
        for track in edit.reach:
            if track.end == end or not track.keys:
                continue
            label = limb_labels.get(track.end) or bone_names.get(track.end, f"0x{track.end:08X}")
            lanes.append(Lane(
                f"reach:{track.end}",
                label,
                tuple(k.frame for k in track.keys),
                tuple(k.frame for k in track.keys if k.pinned),
            ))
        timeline.set_lanes(lanes)
        timeline.set_bands([
            Band(start * 30.0, blend * 30.0, (start + length) * 30.0, join.label)
            for join, (start, length, blend) in zip(edit.joins, edit.join_spans())
        ])
        timeline.set_length(edit.last_frame)
        timeline.set_playhead(self._playback.frame if self._playback.loaded else 0.0)

    def _on_timing_changed(self, *_args) -> None:
        from dataclasses import replace

        if self._clip_edit_syncing or self._clip_edit is None:
            return
        end = self._edit_trim_end.value()
        # The spin rounds its maximum to its decimals, so "at the maximum" means the whole
        # clip; comparing with the exact length read a rounded end as a trim.
        whole = end >= self._edit_trim_end.maximum() - 0.0005
        start = self._edit_trim_start.value()
        self._set_retimed_edit(replace(
            self._clip_edit,
            speed=self._edit_speed.value(),
            trim_start=0.0 if start <= 0.0005 else start,
            trim_end=None if whole else end,
            reverse=self._edit_reverse.isChecked(),
            hold_end=self._edit_hold.value(),
            root_distance=self._edit_distance.value() / 100.0,
            root_yaw=self._edit_yaw.value(),
            mirror=self._edit_mirror.isChecked(),
        ))

    def _add_splice(self) -> None:
        from .clips import read_clip
        from .playback import load_clip

        if self._clip_edit is None:
            return
        entry = self._splice_clip_combo.currentData() if hasattr(self, "_splice_clip_combo") else None
        if entry is None:
            listing = self._built_attr("_clip_list")
            item = listing.currentItem() if listing is not None else None
            entry = item.data(Qt.UserRole) if item is not None else None
        if entry is None:
            self.statusBar().showMessage(
                "Select a donor animation in the clip dropdown or Moves > Raw .paa clips first.")
            return
        region = str(self._splice_region.currentData() or "")
        weight = self._splice_weight.value() / 100.0
        from .background import LatestTask

        if getattr(self, "_splice_task", None) is None:
            self._splice_task = LatestTask(self)
            self._splice_task.setObjectName("animation_splice_read")
            self._splice_task.ready.connect(self._splice_read)

        base = self._clip_edit.base

        def work(cancelled, _progress):
            data = read_clip(entry)
            return None if cancelled() else (entry, region, weight, load_clip(data, entry.name), base)

        self.statusBar().showMessage(f"Reading {entry.name}…")
        self._splice_task.submit(work)

    def _splice_read(self, value, error) -> None:
        from dataclasses import replace

        from tools.paa_motion.edit import Splice, body_regions

        if error or value is None or self._clip_edit is None:
            if error:
                self.statusBar().showMessage(error)
            return
        self.statusBar().clearMessage()
        entry, region, weight, clip, base = value
        if base is not self._clip_edit.base:
            return  # a new edit started while the file was read
        regions = body_regions(self._editor_skeleton())
        if region not in regions:
            return
        splice = Splice(clip, regions[region], weight,
                        label=translate_active_ui_text(
                            f"{_region_label(region)} from {entry.name}"))
        self._set_clip_edit(replace(self._clip_edit, splices=self._clip_edit.splices + (splice,)))

    def _remove_splice(self) -> None:
        from dataclasses import replace

        row = self._splice_list.currentRow()
        if self._clip_edit is None or row < 0:
            return
        splices = list(self._clip_edit.splices)
        if row < len(splices):
            del splices[row]
            self._set_clip_edit(replace(self._clip_edit, splices=tuple(splices)))

    # ── rendering and preview ───────────────────────────────────────

    def _render_clip_edit(self) -> None:
        from .background import LatestTask
        from tools.paa_motion.edit import render

        edit, skeleton = self._clip_edit, self._editor_skeleton()
        if edit is None:
            return
        if getattr(self, "_clip_edit_task", None) is None:
            self._clip_edit_task = LatestTask(self)
            self._clip_edit_task.setObjectName("animation_edit_render")
            self._clip_edit_task.ready.connect(self._clip_edit_ready)
        self._clip_edit_status.setText(translate_active_ui_text("Updating the preview…"))
        self._clip_edit_task.submit(
            lambda cancelled, _progress: (edit, render(edit, skeleton, should_stop=cancelled)))

    def _clip_edit_ready(self, value, error) -> None:
        if error:
            self._clip_edit_pending = None
            if "replaced by a newer edit" not in error:
                self._clip_edit_status.setText(_explain(error))
            return
        if value is None:
            return
        edit, clip = value
        if edit is not self._clip_edit:
            return  # a newer change is already on its way
        self._clip_edit_rendered = clip
        self._clip_edit_rendered_for = edit
        frame = self._playback.frame if self._playback.loaded else 0.0
        playing = self._playback.playing
        self._playback.load(clip, translate_active_ui_text(f"Edited: {self._clip_edit_label}"))
        self._playback.looping = self._playback_loop_box.isChecked()
        self._playback.seek(frame)
        self._playback_slider.setMaximum(max(self._playback.last_frame, 0))
        self._playback_slider.setEnabled(self._playback.last_frame > 0)
        self._playback_play_button.setEnabled(self._playback.last_frame > 0)
        self._playback_rest_button.setEnabled(True)
        if playing:
            self._playback.playing = True
        self._apply_playback_frame()
        bones = sum(1 for track in clip.tracks if track.animated)
        self._clip_edit_status.setText(translate_active_ui_text(
            f"Showing the edited animation: {clip.duration:.2f} s, {bones} animated bone(s)."))
        self._refresh_clip_edit_controls()
        self._refresh_motion_visuals()
        check_sync = getattr(self, "_check_duration_sync", None)
        if callable(check_sync):
            check_sync()
        pending, self._clip_edit_pending = self._clip_edit_pending, None
        if pending is not None:
            pending()

    def _on_editor_frame(self) -> None:
        """The playhead moved: show the selected bone's offset at the new moment."""

        if getattr(self, "_clip_edit", None) is not None:
            self._key_timeline.set_playhead(self._playback.frame if self._playback.loaded else 0.0)
            from .layout_util import is_current_page

            if not is_current_page(self._built_attr("_animation_editor_page")):
                return
            self._sync_pose_values()
            self._sync_reach_values()
            self._show_edited_bone()
            self._refresh_motion_visuals(handles_only=True)

    def _refresh_motion_visuals(self, *_args, handles_only: bool = False) -> None:
        from .layout_util import is_current_page
        from .model import Vec3
        from tools.paa_motion.edit import sample_motion_paths, sample_pose_ghosts

        viewport = getattr(self, "_viewport", None)
        if viewport is None or not self._tab_built("edit"):
            return
        edit, skeleton = self._clip_edit, self._editor_skeleton()
        if edit is None or not is_current_page(self._built_attr("_animation_editor_page")):
            viewport.clear_motion_paths()
            return
        show_paths = self._edit_show_paths.isChecked()
        show_ghosts = self._edit_show_ghosts.isChecked()
        clip = (
            self._clip_edit_rendered
            if self._clip_edit_rendered is not None and self._clip_edit_rendered_for is edit
            else edit.base
        )
        key = (id(clip), id(skeleton), bool(show_paths), bool(show_ghosts))
        cached = self._motion_visuals_cache
        if cached is not None and cached[0] == key:
            paths, ghosts = cached[1], cached[2]
        elif handles_only and cached is not None:
            paths, ghosts = cached[1], cached[2]
        else:
            paths = sample_motion_paths(clip, skeleton, steps=24) if show_paths else None
            ghosts = sample_pose_ghosts(clip, skeleton, count=4) if show_ghosts else ()
            self._motion_visuals_cache = (key, paths, ghosts)
        handles: dict = {}
        if show_paths and paths is not None:
            end_pt = paths.get("root_end")
            if end_pt is not None:
                handles["root_end"] = Vec3(end_pt[0], 0.02, end_pt[2])
        end_hash = self._selected_reach_end()
        session = self._session
        if show_paths and skeleton is not None and end_hash:
            bone = next((b for b in skeleton.bones if b.name_hash == end_hash), None)
            if bone is not None:
                matrices = getattr(session, "pose_matrices", None)
                m = matrices[bone.index] if matrices and bone.index < len(matrices) else bone.bind_matrix
                if m and len(m) >= 15:
                    handles["reach_target"] = Vec3(float(m[12]), float(m[13]), float(m[14]))
        viewport.set_motion_paths(paths, ghosts, show_paths=show_paths, show_ghosts=show_ghosts,
                                  handles=handles)

    def _on_root_handle_dragged(self, target_x: float, target_z: float) -> None:
        from tools.paa_motion.edit import sample_motion_paths

        edit, skeleton = self._clip_edit, self._editor_skeleton()
        if edit is None or skeleton is None:
            return
        cache = self._motion_base_root_cache
        if cache is None or cache[0] != (id(edit.base), id(skeleton)):
            base_paths = sample_motion_paths(edit.base, skeleton, steps=2)
            rs, re_ = base_paths["root_start"], base_paths["root_end"]
            cache = ((id(edit.base), id(skeleton)), rs, (re_[0] - rs[0], re_[2] - rs[2]))
            self._motion_base_root_cache = cache
        _key, start_xyz, (base_dx, base_dz) = cache
        dx = float(target_x) - start_xyz[0]
        dz = float(target_z) - start_xyz[2]
        dist_len = math.hypot(dx, dz)
        base_len = math.hypot(base_dx, base_dz)
        if base_len > 0.05:
            dist_pct = min(300.0, max(0.0, dist_len / base_len * 100.0))
            raw_yaw = math.degrees(math.atan2(dx, dz) - math.atan2(base_dx, base_dz))
        else:
            dist_pct = float(self._edit_distance.value())
            raw_yaw = math.degrees(math.atan2(dx, dz))
        yaw = ((raw_yaw + 180.0) % 360.0) - 180.0
        self._clip_edit_syncing = True
        self._edit_distance.setValue(round(dist_pct, 0))
        self._edit_yaw.setValue(round(yaw, 1))
        self._clip_edit_syncing = False
        self._clip_edit_dragging = True
        try:
            self._on_timing_changed()
        finally:
            self._clip_edit_dragging = False

    def _on_reach_handle_dragged(self, dx: float, dy: float, dz: float) -> None:
        if self._clip_edit is None or not self._selected_reach_end():
            return
        axes = self._reach_axes()
        self._clip_edit_syncing = True
        for spin, axis in zip(self._reach_move, axes):
            delta_cm = (dx * axis[0] + dy * axis[1] + dz * axis[2]) * 100.0
            spin.setValue(round(spin.value() + delta_cm, 1))
        self._clip_edit_syncing = False
        self._clip_edit_dragging = True
        try:
            self._set_reach_key()
        finally:
            self._clip_edit_dragging = False

    def _show_edited_bone(self) -> None:
        from .model import Vec3

        session, skeleton = self._session, self._editor_skeleton()
        name_hash = self._selected_bone_hash()
        if session is None or skeleton is None or not name_hash:
            return
        from .layout_util import is_current_page

        if not is_current_page(self._built_attr("_animation_editor_page")):
            return
        bone = next((b for b in skeleton.bones if b.name_hash == name_hash), None)
        if bone is None:
            return
        matrices = getattr(session, "pose_matrices", None)
        matrix = matrices[bone.index] if matrices and bone.index < len(matrices) else bone.bind_matrix
        if matrix and len(matrix) >= 15:
            self._viewport.set_gizmo_anchor(Vec3(matrix[12], matrix[13], matrix[14]))

    # ── keeping the controls honest ─────────────────────────────────

    def _sync_pose_values(self) -> None:
        from tools.paa_motion.edit import pose_offset

        edit = self._clip_edit
        track = edit.pose_track(self._selected_bone_hash()) if edit is not None else None
        if track is not None and track.keys:
            rotation, translation = pose_offset(track, self._editor_frame())
        else:
            rotation, translation = (0.0, 0.0, 0.0, 1.0), (0.0, 0.0, 0.0)
        euler = Quat(*rotation).to_euler_degrees()
        self._clip_edit_syncing = True
        for spin, value in zip(self._pose_turn, euler):
            spin.setValue(round(value, 1))
        for spin, value in zip(self._pose_move, translation):
            spin.setValue(round(value * 100.0, 1))
        self._clip_edit_syncing = False

    def _sync_reach_values(self) -> None:
        from tools.paa_motion.edit import reach_offset

        edit = self._clip_edit
        end = self._selected_reach_end()
        track = edit.reach_track(end) if edit is not None and end else None
        if track is not None:
            offset, weight, _pinned = reach_offset(track, self._editor_frame())
        else:
            offset, weight = (0.0, 0.0, 0.0), 1.0
        axes = self._reach_axes()
        self._clip_edit_syncing = True
        for spin, axis in zip(self._reach_move, axes):
            spin.setValue(round(sum(o * a for o, a in zip(offset, axis)) * 100.0, 1))
        self._reach_weight.setValue(round(weight * 100.0))
        self._reach_keep_angle.setChecked(track.keep_angle if track is not None else True)
        self._reach_spine_give.setValue(round((track.spine_give if track is not None else 0.0) * 100.0))
        self._reach_joint_limits.setChecked(track.joint_limits if track is not None else True)
        self._clip_edit_syncing = False

    def _refresh_clip_edit_controls(self) -> None:
        if (self.__dict__.get("_clip_blend_query") is not None
                and self._clip_blend_query != (self._clip_edit_target, id(self._clip_edit))):
            self._clear_clip_blend_note()
        edit = getattr(self, "_clip_edit", None)
        active = edit is not None
        self._clip_edit_body.setEnabled(active)
        if "_advanced_edit_layers" in self.__dict__:
            self._advanced_edit_layers.setEnabled(active)
        for widget in (self._clip_edit_add_button, self._clip_edit_export_button,
                       self._clip_edit_reset_button, self._clip_edit_target_button):
            widget.setEnabled(active)
        self._refresh_history_buttons()
        self._clip_edit_undo_button.setEnabled(active and bool(self._clip_edit_undo))
        if not active:
            self._refresh_timeline()
            return
        changed = translate_active_ui_text("edited") if not edit.is_identity else ""
        self._clip_edit_title.setText(
            f"{self._clip_edit_label}  ({edit.duration:.2f} s{', ' + changed if changed else ''})")
        self._clip_edit_target_label.setText(
            self._clip_edit_target or translate_active_ui_text(
                "Not chosen yet: select an animation in Moves > Raw .paa clips, then Use "
                "the selected animation."))
        self._clip_edit_add_button.setEnabled(bool(self._clip_edit_target))
        badge = getattr(self, "__dict__", {}).get("_moves_active_badge")
        if badge is not None:
            if self._has_unsaved_clip_edit():
                badge.setText(translate_active_ui_text("Unsaved clip edits"))
                badge.setVisible(True)
            elif badge.text() == translate_active_ui_text("Unsaved clip edits"):
                badge.setText("")
                badge.setVisible(False)

        self._clip_edit_syncing = True
        self._edit_speed.setValue(edit.speed)
        self._edit_trim_start.setMaximum(edit.base_length)
        self._edit_trim_end.setMaximum(edit.base_length)
        start, end = edit.span
        self._edit_trim_start.setValue(start)
        self._edit_trim_end.setValue(end)
        self._edit_reverse.setChecked(edit.reverse)
        self._edit_hold.setValue(edit.hold_end)
        self._edit_distance.setValue(edit.root_distance * 100.0)
        self._edit_yaw.setValue(edit.root_yaw)
        self._edit_mirror.setChecked(edit.mirror)
        track = edit.pose_track(self._selected_bone_hash())
        self._pose_smooth.setChecked(track.smooth if track is not None else True)
        self._clip_edit_syncing = False
        self._sync_pose_values()

        self._pose_keys.clear()
        for key in (track.keys if track is not None else ()):
            roll, pitch, yaw = Quat(*key.rotation).to_euler_degrees()
            self._pose_keys.addItem(translate_active_ui_text(
                f"{key.frame / 30.0:.2f} s  (frame {key.frame}): turn {roll:.0f}°, {pitch:.0f}°, "
                f"{yaw:.0f}°"))
            self._pose_keys.item(self._pose_keys.count() - 1).setData(Qt.UserRole, key.frame)
        self._splice_list.clear()
        for splice in edit.splices:
            self._splice_list.addItem(f"{splice.label}  ({splice.weight:.0%})")

        self._sync_reach_values()
        end = self._selected_reach_end()
        reach = edit.reach_track(end) if end else None
        self._reach_keys.clear()
        axes = self._reach_axes()
        for key in (reach.keys if reach is not None else ()):
            left, up, forward = (sum(o * a for o, a in zip(key.offset, axis)) * 100.0 for axis in axes)
            if key.pinned:
                what = translate_active_ui_text("planted")
            elif key.weight <= 0.0 or not any(abs(v) > 1e-9 for v in key.offset):
                what = translate_active_ui_text("let go")
            else:
                what = translate_active_ui_text(
                    f"leftward {left:.0f}, upward {up:.0f}, ahead {forward:.0f} cm")
            self._reach_keys.addItem(translate_active_ui_text(
                f"{key.frame / 30.0:.2f} s  (frame {key.frame}): {what}"))
            self._reach_keys.item(self._reach_keys.count() - 1).setData(Qt.UserRole, key.frame)
        has_limbs = self._reach_end_box.count() > 0
        for widget in (self._reach_plant, self._reach_release, self._reach_keep_angle,
                       self._reach_weight, self._reach_spine_give, self._reach_joint_limits,
                       *self._reach_move):
            widget.setEnabled(has_limbs)
        if "_facial_list" in self.__dict__:
            self._facial_list.clear()
            for layer in edit.facial:
                self._facial_list.addItem(
                    f"{layer.label or 'Facial'} ({layer.start:.2f}s+{layer.duration:.2f}s, {layer.strength:.0%})"
                )
        previous_join_row = self._join_list.currentRow()
        self._join_list.clear()
        base_stem = (self._clip_edit_label or "Base clip").rsplit("/", 1)[-1].removesuffix(".paa")
        chain_blocks = [f"[{base_stem}]"]
        for join, (start, _length, blend) in zip(edit.joins, edit.join_spans()):
            self._join_list.addItem(translate_active_ui_text(
                f"{join.label}  (from {start:.2f} s, fade {blend:.2f} s)"))
            join_stem = str(join.label or "Clip").rsplit("/", 1)[-1].removesuffix(".paa")
            chain_blocks.append(f"──({blend:.2f}s fade)──▶ [{join_stem}]")
        if edit.joins:
            self._join_chain_strip.setText(" ".join(chain_blocks))
            restored = max(0, min(previous_join_row, self._join_list.count() - 1))
            self._join_list.setCurrentRow(restored)
        else:
            self._join_chain_strip.setText(translate_active_ui_text(
                f"[{base_stem}] — pick a follow-up clip above and click Join to snap a combo chain."
            ))
        self._sync_join_buttons()
        self._refresh_timeline()

    # ── using the result ────────────────────────────────────────────

    def _choose_clip_edit_target(self) -> None:
        listing = self._built_attr("_clip_list")
        item = listing.currentItem() if listing is not None else None
        entry = item.data(Qt.UserRole) if item is not None else None
        if entry is None:
            pb_entry = getattr(self, "_playback_entry", None)
            if pb_entry is not None and str(getattr(pb_entry, "path", "") or "").startswith("character/"):
                entry = pb_entry
        if entry is None or not str(entry.path).startswith("character/"):
            self.statusBar().showMessage(
                "Select the animation to replace in Moves > Raw .paa clips first.")
            return
        self._clip_edit_entry = entry
        self._set_clip_edit_target(entry.path)

    def _read_target_template_clip(self, target_path: str):
        """Load the vanilla target `.paa` as a container template if available and unpacked."""

        from tools.paa_motion.format import FLAG_PACKED, PaaFormatError, parse_paa

        from .clips import read_clip

        clean = str(target_path or "").replace("\\", "/").strip("/").lower()
        if not clean:
            return None
        raw = None
        for candidate in (getattr(self, "_clip_edit_entry", None), getattr(self, "_playback_entry", None)):
            if candidate is not None and str(getattr(candidate, "path", "") or "").replace("\\", "/").strip("/").lower() == clean:
                try:
                    raw = read_clip(candidate)
                except Exception:  # noqa: BLE001
                    raw = None
                break
        if raw is None and getattr(self, "_clip_index", None) is not None:
            for item in getattr(self._clip_index, "entries", ()) or ():
                if str(getattr(item, "path", "") or "").replace("\\", "/").strip("/").lower() == clean:
                    try:
                        raw = read_clip(item)
                    except Exception:  # noqa: BLE001
                        raw = None
                    break
        if raw is None:
            for reader_name in ("_archive_bytes", "_archive_or_baseline"):
                reader = getattr(self, reader_name, None)
                if callable(reader):
                    try:
                        data = reader(clean)
                        if data:
                            raw = bytes(data)
                            break
                    except Exception:  # noqa: BLE001
                        pass
        if not raw:
            return None
        try:
            clip = parse_paa(raw, name=clean.rsplit("/", 1)[-1].removesuffix(".paa"))
        except (PaaFormatError, ValueError):
            return None
        if clip.flags & FLAG_PACKED or any(t.packed for t in clip.tracks):
            return None
        return clip

    def _set_clip_edit_target(self, path: str) -> None:
        self._clip_edit_target = path
        self._refresh_clip_edit_controls()

    def _when_rendered(self, action) -> None:
        """Run `action` once the preview matches the current edit, baking it first if needed.

        Saving used to bake the clip again on the UI thread, which on a long mirrored clip
        froze the window for seconds after the preview had already done the same work.
        """

        if self._clip_edit is None:
            return
        if self._clip_edit_rendered_for is self._clip_edit and self._clip_edit_rendered is not None:
            action()
            return
        self._clip_edit_pending = action
        self._clip_edit_timer.stop()
        self._render_clip_edit()

    def _rendered_bytes(self) -> Optional[bytes]:
        from tools.paa_motion.encode import PaaEncodeError, encode_paa

        if self._clip_edit_rendered is None:
            return None
        try:
            return encode_paa(self._clip_edit_rendered)
        except (PaaEncodeError, ValueError) as exc:
            QMessageBox.warning(self, "Edit animation", str(exc))
            return None

    def _export_clip_edit(self) -> None:
        if self._clip_edit is None:
            return
        name = (self._clip_edit_target.rsplit("/", 1)[-1] if self._clip_edit_target
                else f"{_file_stem(self._clip_edit_label)}.paa")
        path, _filter = QFileDialog.getSaveFileName(self, "Export animation", name,
                                                    "Crimson Desert motion (*.paa)")
        if path:
            self._when_rendered(lambda: self._write_clip_edit(path))

    def _write_clip_edit(self, path: str) -> None:
        from pathlib import Path
        from cdmw.core.protected_roots import ProtectedGameFolderWrite, check_writable

        data = self._rendered_bytes()
        if data is None:
            return
        try:
            check_writable(Path(path))
            with open(path, "wb") as handle:
                handle.write(data)
        except (ProtectedGameFolderWrite, OSError) as exc:
            QMessageBox.warning(self, "Export animation", str(exc))
            return
        self.statusBar().showMessage(f"Wrote {path}")
        self._check_clip_blend_uses()

    def _clear_clip_blend_note(self):
        task = self.__dict__.get("_clip_blend_task")
        if task is not None:
            task.cancel()
        self._clip_blend_query = None
        note = self.__dict__.get("_clip_blend_note")
        if note is not None:
            note.setText("")
            note.setToolTip("")

    def _check_clip_blend_uses(self):
        from cdmw.services.action_chart_timing import TIME_EPSILON
        from tools.paa_motion.timing import duration_seconds

        self._clear_clip_blend_note()
        factory = getattr(getattr(self, "_motion_services", None), "clip_blend_uses", None)
        target = self._clip_edit_target
        if not target or not callable(factory) or self._clip_edit_rendered is None:
            return
        try:
            duration = duration_seconds(self._clip_edit_rendered)
            if abs(duration - duration_seconds(self._clip_edit.base)) <= TIME_EPSILON:
                return
        except ValueError:
            return
        self._clip_blend_query = target, id(self._clip_edit)
        self._run_combat_job("_clip_blend_task", "clip_blend_uses", factory(target), self._clip_blend_uses_ready)

    def _clip_blend_uses_ready(self, result, error):
        if self._clip_blend_query != (self._clip_edit_target, id(self._clip_edit)):
            return
        if error:
            self._clip_blend_note.setText(translate_active_ui_text("Could not check blend references."))
            return
        if not result:
            return
        details = []
        for space, rows in result:
            details.append(space)
            details.extend(f"{path}  #{animation}" for path, animation in rows)
        first, rows = result[0]
        preview = first.rsplit("/", 1)[-1]
        if rows:
            preview += f" → {rows[0][0].rsplit('/', 1)[-1]} #{rows[0][1]}"
        if len(result) > 1 or len(rows) > 1:
            preview += " …"
        note = translate_active_ui_text("Retimed clip. Check blend phases and chart end times.")
        self._clip_blend_note.setText(f"{note} {preview}")
        self._clip_blend_note.setToolTip("\n".join(details))

    def _add_clip_edit_to_mod(self) -> None:
        if self._edits is not None and self._clip_edit_target:
            self._when_rendered(self._put_clip_edit_in_mod)

    def _put_clip_edit_in_mod(self) -> None:
        from tools.paa_motion.encode import PaaEncodeError, encode_paa
        from tools.paa_motion.retarget import conform_clip_to_template

        target = self._clip_edit_target
        if self._edits is None or not target:
            return
        if getattr(self, "_clip_edit_model", "") != self._current_model():
            self._clip_edit_status.setText(translate_active_ui_text(
                "This animation was edited on another character. Start the edit again on this "
                "one."))
            return
        if self._clip_edit_rendered is None:
            return
        clip_to_encode = self._clip_edit_rendered
        if not self._clip_edit_from_game:
            tpl = self._read_target_template_clip(target)
            if tpl is not None:
                clip_to_encode = conform_clip_to_template(
                    clip_to_encode, tpl, self._editor_skeleton()
                )
        try:
            data = encode_paa(clip_to_encode)
        except (PaaEncodeError, ValueError) as exc:
            QMessageBox.warning(self, "Edit animation", str(exc))
            return
        scope_combo = self.__dict__.get("_clip_edit_scope_combo")
        scope_mode = str(scope_combo.currentData() or "replace") if scope_combo is not None else "replace"
        if scope_mode == "move_only":
            pinned = getattr(self, "_clip_edit_combat_target", None)
            combat_path = str(getattr(self, "_combat_path", "") or "")
            tracks = self._combat_timeline.tracks() if "_combat_timeline" in self.__dict__ else None
            if not combat_path or tracks is None:
                self._clip_edit_status.setText(translate_active_ui_text(
                    "This move only needs a move open in Moves > Playable sets or All charts."))
                return
            if pinned is not None and (combat_path, int(tracks.animation)) != pinned:
                self._clip_edit_status.setText(translate_active_ui_text(
                    "A different move is open now; reopen or re-import for this move first."))
                return
            chart_stem = combat_path.rsplit("/", 1)[-1].split(".", 1)[0]
            stem = target[:-4] if target.lower().endswith(".paa") else target
            custom_target = f"{stem}_custom_{chart_stem}_m{int(tracks.animation)}.paa"
            clip_rel = (custom_target[len("character/motion/"):]
                        if custom_target.lower().startswith("character/motion/") else custom_target)
            queued_ok = self._queue_combat_edits([{
                "type": "resource",
                "animation": int(tracks.animation),
                "clip": clip_rel,
            }])
            if not queued_ok:
                self._clip_edit_status.setText(translate_active_ui_text(
                    "Could not repoint this move in the action chart; custom .paa was not added."))
                return
            if not self._record_clip_replacement(custom_target, data, self._clip_edit_label, original=None):
                undo_combat = getattr(self, "_undo_combat_edit", None)
                if callable(undo_combat):
                    undo_combat()
                return
            self._clip_edit_saved_edit = self._clip_edit
            self._refresh_clip_edit_controls()
            self._clip_edit_status.setText(translate_active_ui_text(
                "Added custom .paa and repointed this move only in Your mod (experimental)."))
            self._clear_clip_blend_note()
            return
        original = None
        entry = self._clip_edit_entry
        if self._clip_edit_from_game and entry is not None and entry.path == target:
            try:
                original = encode_paa(self._clip_edit.base)
            except ValueError:
                original = None
        if self._record_clip_replacement(target, data, self._clip_edit_label, original):
            self._clip_edit_saved_edit = self._clip_edit
            self._refresh_clip_edit_controls()
            self._check_clip_blend_uses()

    def _record_clip_replacement(self, target, data, source, original=None) -> bool:
        from .editing import EditError, OP_EDIT_ANIMATION, OperationScope

        if original is not None and original == data:
            self._clip_edit_status.setText(translate_active_ui_text(
                "Nothing changed yet: edit the animation first."))
            return False
        previous = self._clip_edit_ops.get(target)
        scope = OperationScope(
            kind=OP_EDIT_ANIMATION,
            model=self._session.model if self._session is not None else "",
            allowed_animation_targets=(target,),
        )
        label = translate_active_ui_text(f"Edited animation: {target.rsplit('/', 1)[-1][:-4]}")
        try:
            # Adding the same animation again replaces the earlier version in the mod, but only
            # if the new one is recorded: on a failure the earlier version stays.
            with self._edits.keep_on_failure():
                if previous and any(op.operation_id == previous for op in self._edits.operations()):
                    self._edits.discard_operation(previous)
                with self._edits.begin_operation(scope, label=label) as handle:
                    handle.replace_clip(target, data, source, original)
        except EditError as exc:
            QMessageBox.warning(self, "Edit animation", _explain(str(exc)))
            return False
        operation = self._edits.latest_operation()
        if operation is not None:
            self._clip_edit_ops[target] = operation.operation_id
        self._after_edit()
        self._clip_edit_status.setText(translate_active_ui_text(
            "Added to Your mod. Save it there; edit again and add again to replace this version."))
        return True

    # ── Facial expressions, cross-rig retarget & Motion Pack export ──

    def _browse_facial_clip(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            translate_active_ui_text("Choose facial .paa clip"),
            "",
            "Crimson Desert motion (*.paa)",
        )
        if path:
            self._facial_browse_path = path
            self.statusBar().showMessage(path)

    def _add_facial_layer(self) -> None:
        from pathlib import Path
        from .background import LatestTask
        from .clips import read_clip
        from tools.paa_motion.format import parse_paa

        if self._clip_edit is None:
            return
        disk_path = str(getattr(self, "_facial_browse_path", "") or "").strip()
        entry = self._facial_clip_combo.currentData() if hasattr(self, "_facial_clip_combo") else None
        if not disk_path and entry is None:
            self.statusBar().showMessage(translate_active_ui_text(
                "Pick or browse a facial expression .paa clip first."
            ))
            return

        if getattr(self, "_facial_task", None) is None:
            self._facial_task = LatestTask(self)
            self._facial_task.setObjectName("animation_facial_read")
            self._facial_task.ready.connect(self._facial_read)

        base = self._clip_edit.base
        params = (
            self._facial_start.value(),
            self._facial_duration.value(),
            self._facial_strength.value() / 100.0,
            self._facial_fade.value(),
            str(self._facial_ease.currentData() or "smooth"),
            bool(self._facial_play_motion.isChecked()),
        )

        def work(cancelled, _progress):
            if cancelled():
                return None
            if disk_path and Path(disk_path).is_file():
                p = Path(disk_path)
                clip = parse_paa(p.read_bytes(), name=p.stem)
                label = p.stem
            else:
                clip = parse_paa(read_clip(entry), name=entry.name)
                label = entry.name
            return None if cancelled() else (clip, label, params, base)

        self._facial_browse_path = ""
        self._facial_task.submit(work)

    def _facial_read(self, value, error) -> None:
        from dataclasses import replace
        from tools.paa_motion.facial import FacialLayer

        if error or value is None or self._clip_edit is None:
            if error:
                self.statusBar().showMessage(str(error))
            return
        clip, label, params, base = value
        if base is not self._clip_edit.base:
            return
        start, duration, strength, fade, ease_mode, play_motion = params
        layer = FacialLayer(
            source=clip,
            label=label,
            start=start,
            duration=duration,
            strength=strength,
            fade_in=fade,
            fade_out=fade,
            ease=ease_mode,
            play_motion=play_motion,
        )
        self._set_clip_edit(replace(self._clip_edit, facial=self._clip_edit.facial + (layer,)))

    def _remove_facial_layer(self) -> None:
        from dataclasses import replace

        if self._clip_edit is None:
            return
        row = self._facial_list.currentRow()
        if row < 0 or row >= len(self._clip_edit.facial):
            return
        kept = list(self._clip_edit.facial)
        del kept[row]
        self._set_clip_edit(replace(self._clip_edit, facial=tuple(kept)))

    def _export_motion_pack(self) -> None:
        if self._clip_edit is None:
            return
        stem = (self._clip_edit_target.rsplit("/", 1)[-1].removesuffix(".paa")
                if self._clip_edit_target else _file_stem(self._clip_edit_label, "motion"))
        path, _filter = QFileDialog.getSaveFileName(
            self,
            translate_active_ui_text("Export Motion Pack"),
            f"{stem}.fapspack",
            "Motion Pack (*.fapspack);;Canonical Motion (*.motion)",
        )
        if path:
            self._when_rendered(lambda: self._write_motion_pack(path))

    def _write_motion_pack(self, path: str) -> None:
        from pathlib import Path
        from cdmw.core.protected_roots import ProtectedGameFolderWrite, check_writable
        from tools.paa_motion.motion_pack import MotionPackError, export_clip_as_motion_pack

        clip = self._clip_edit_rendered
        skeleton = self._editor_skeleton()
        if clip is None or skeleton is None:
            return
        try:
            target = Path(path)
            check_writable(target)
            export_clip_as_motion_pack(clip, skeleton, target)
        except (ProtectedGameFolderWrite, MotionPackError, OSError) as exc:
            QMessageBox.warning(self, translate_active_ui_text("Export Motion Pack"), str(exc))
            return
        self.statusBar().showMessage(f"Wrote {path}")

    def _other_rig_motion(self, paa_path, pab_path=None):
        """The motion in ``paa_path`` and the skeleton it moves: ``pab_path``, else the one the file names in the
        game archives. The skeleton is None when it has to be chosen."""

        from pathlib import Path
        from cdmw.modding.skeleton_parser import parse_pab
        from tools.paa_motion.format import parse_paa

        paa_path = Path(paa_path)
        clip = parse_paa(paa_path.read_bytes(), name=paa_path.stem)
        if pab_path:
            return clip, parse_pab(Path(pab_path).read_bytes(), Path(pab_path).name)
        declared = str(getattr(clip, "skeleton_path", "") or "").replace("\\", "/").strip("/")
        reader = getattr(self, "_archive_bytes", None)
        if declared and callable(reader):
            try:
                pab_bytes = reader(declared)
                if pab_bytes:
                    return clip, parse_pab(bytes(pab_bytes), declared)
            except Exception:  # noqa: BLE001 - not in the archives: the .pab file is asked for instead
                pass
        return clip, None

    @staticmethod
    def _fitted_to_this_rig(clip, skeleton, target_skeleton, template, should_stop):
        from tools.paa_motion.fit import FitOptions, retarget_paa_between_skeletons

        return retarget_paa_between_skeletons(
            clip, skeleton, target_skeleton, template=template,
            fit_options=FitOptions(floor=True, contacts=True, clearance=True), should_stop=should_stop).clip

    def _retarget_paa_from_other_rig(self) -> None:
        from pathlib import Path
        from .background import LatestTask

        target_skel = self._editor_skeleton()
        if target_skel is None or not getattr(target_skel, "bones", ()):
            QMessageBox.warning(
                self,
                translate_active_ui_text("Retarget .paa from another rig"),
                translate_active_ui_text("Load a target character first before retargeting."),
            )
            return
        paa_path_str, _ = QFileDialog.getOpenFileName(
            self,
            translate_active_ui_text("Choose source .paa animation"),
            "",
            "Crimson Desert motion (*.paa)",
        )
        if not paa_path_str:
            return
        paa_path = Path(paa_path_str)
        try:
            src_clip, src_skel = self._other_rig_motion(paa_path)
            if src_skel is None:
                pab_path_str, _ = QFileDialog.getOpenFileName(
                    self,
                    translate_active_ui_text("Choose source .pab skeleton"),
                    str(paa_path.parent),
                    "Crimson Desert skeleton (*.pab)",
                )
                if not pab_path_str:
                    return
                src_clip, src_skel = self._other_rig_motion(paa_path, pab_path_str)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, translate_active_ui_text("Retarget .paa from another rig"), str(exc))
            return

        if getattr(self, "_retarget_rig_task", None) is None:
            self._retarget_rig_task = LatestTask(self)
            self._retarget_rig_task.setObjectName("animation_retarget_cross_rig")
            self._retarget_rig_task.ready.connect(self._on_retarget_rig_done)

        template = self._clip_edit.base if self._clip_edit is not None else (
            self._playback.clip if self._playback.loaded else None
        )
        label = paa_path.stem

        def work(cancelled, _progress):
            if cancelled():
                return None
            clip = self._fitted_to_this_rig(src_clip, src_skel, target_skel, template, cancelled)
            return None if cancelled() else (clip, label)

        self.statusBar().showMessage(translate_active_ui_text("Retargeting animation across rigs…"))
        self._retarget_rig_task.submit(work)

    def _on_retarget_rig_done(self, value, error) -> None:
        if error:
            QMessageBox.warning(self, translate_active_ui_text("Retarget .paa from another rig"), str(error))
            return
        if value is None:
            return
        clip, label = value
        self._apply_mocap_result(clip, label, None, raw_clip=clip)
