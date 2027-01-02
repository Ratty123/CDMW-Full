"""Placement Studio window.

Runs standalone (`scripts/placement_studio.py`) and embedded as a tool tab (`tab.py`). Both use
the same widget tree, so there is one implementation to keep working.

Asset preparation runs separately from the UI in the embedded and standalone application.
The viewport draws its own geometry rather than driving a helper process.

The view takes the left of the window and a column of task tabs the right: Carry, Moves &
Speed, Edit, Armour, Your mod, Advanced and Help (see `window_tasks.py` for why it is laid out
by task). In CDMW the tab is called Motion & Combat; Moves & Speed > Speed is the Animation
speed page that used to be the Speed & Prefabs tab (`window_speed.py`). The attach-point tree and the inspector answering *what else moves if I change
this?* are under Advanced.
"""

from __future__ import annotations

from typing import Dict, List, Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QAction, QFont, QPalette
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QSplitter,
    QStatusBar,
    QStackedWidget,
    QTextBrowser,
    QTreeWidget,
    QTreeWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from cdmw.domain.part_names import same_part_name
from cdmw.ui.list_columns import ListBesideView, ListColumns
from cdmw.ui.page_header import PAGE_MARGIN, PANEL_GAP, cell_tint, panel

from .corpus import Baseline
from .layout_util import fit_popup as _fit_popup, let_header_shrink
from .clip_names import part_label, socket_label
from .editing import EditSession
from .model import SWORD_ROW, PlacementBinding, Vec3, sword_row
from .session import PlacementSession
from .glossary import tip
from .report_style import inspector_html
from .viewport import SkeletonViewport
from .window_animation import AnimationTabMixin
from .window_animation_editor import AnimationEditorMixin
from .window_loading import StudioLoadingMixin
from .window_editing import EditPanelMixin
from .window_armour import ArmourPickerMixin
from .window_carry import CarryPickerMixin
from .window_clips import ClipBrowserMixin
from .window_constraints import SecondaryMotionMixin
from .window_live_mocap import LiveMocapMixin
from .window_playback import PlaybackMixin
from .window_rig_behaviour import RigBehaviourMixin
from .window_rig_tabs import RigTabsMixin
from .window_save import SaveModMixin
from .window_tasks import TaskPanelMixin
from .window_timing import TimingPanelMixin
from .window_carry_guide import CarryGuideMixin
from .window_speed import MovesSpeedMixin
from .window_combat import MotionCombatMixin
from .window_combat_inspector import CombatInspectorMixin
from .window_blend import BlendSpaceMixin
from .window_moves_browser import MovesBrowserMixin

class PosedMesh:
    """Deformed geometry the viewport can draw without a per-frame Vec3 rebuild.

    Exposes `points` as an (N, 3) array for the fast projection path, and `vertices` lazily
    for the few callers — bounds, clipping — that still want objects.

    A pose can also arrive as the work to do rather than its result: `compute` returns the
    points on first use, and `pose_key` names the pose so an unchanged one is recognised
    without skinning it. Skinning a dressed body is a dozen NumPy passes over every vertex,
    and on the UI thread beside a busy loader it was most of what froze playback; deferred,
    the viewport's layer worker does it while it plans the frame.
    """

    __slots__ = ("_points", "_compute", "pose_key", "triangles", "name", "groups", "_vertices")

    def __init__(self, points=None, triangles=(), name: str = "posed body", groups=None, *,
                 compute=None, pose_key=None) -> None:
        self._points = points
        self._compute = compute if points is None else None
        self.pose_key = pose_key
        self.triangles = triangles
        self.name = name
        #: One index per triangle naming which worn piece it came from, or None when the set
        #: was never split. The body and its armour arrive as separate meshes and are merged
        #: for drawing, so this is the only surviving record of where a helmet ends.
        self.groups = groups
        self._vertices = None

    @property
    def points(self):
        compute = self._compute
        if self._points is None and compute is not None:
            # Two threads asking at once both compute the same array; either result is right.
            self._points = compute()
            self._compute = None
        return self._points

    @property
    def deferred(self) -> bool:
        """Whether the points are still to be computed."""

        return self._points is None and self._compute is not None

    @property
    def vertices(self):
        if self._vertices is None:
            self._vertices = tuple(
                Vec3(float(x), float(y), float(z)) for x, y, z in self.points
            )
        return self._vertices

    @property
    def empty(self) -> bool:
        return len(self.points) == 0 or len(self.triangles) == 0

    def bounds(self):
        if not len(self.points):
            return (Vec3(), Vec3())
        low = self.points.min(axis=0)
        high = self.points.max(axis=0)
        return (Vec3(*(float(c) for c in low)), Vec3(*(float(c) for c in high)))


#: Whether a drag in the view moves the camera with the pointer; off turns the character.
_REVERSE_ORBIT = "placement_studio/reverse_view_drag"

_ROLE_SOCKET = Qt.UserRole + 1
_ROLE_PART = Qt.UserRole + 2



#: Which tab builds each attribute that is created only when that tab is built. Reading one
#: before then builds the tab (`PlacementStudioWindow.__getattr__`); state that loaders and
#: other tabs write while a tab is closed is created up front by the `_init_*_state` methods
#: instead. `tests/test_placement_studio_lazy_tabs.py` checks this list against the builders.
_LAZY_TAB_NAMES = {
    "animations": (
        "_animation_page _animation_stack _animation_switch "
        "_moves_active_bar _moves_active_label _moves_active_badge _moves_foreign_back_button "
        "_moves_source_switch _moves_source_stack "
        "_playable_chart_box _playable_move_filter _playable_move_list _playable_status "
        "_clip_category_box _clip_facets _clip_list _clip_load_button _clip_lod_box _clip_rig_box _clip_search "
        "_speed_host_layout _speed_note _speed_page "
        "_audition_panel _charts_animation_box _charts_back_button _charts_filter _charts_list "
        "_charts_play_button _charts_status _combat_add_button _combat_add_menu _combat_apply_all "
        "_combat_apply_button _combat_apply_timing_button _combat_delete_button _combat_duplicate_button "
        "_combat_end_spin _combat_field_box _combat_field_hint _combat_footer _combat_form "
        "_combat_friendly_apply_button _combat_friendly_apply_fn _combat_friendly_box "
        "_combat_friendly_layout _combat_friendly_widgets _combat_inspector_page _combat_mirror "
        "_combat_only_this _combat_play_button _combat_raw_section _combat_shared "
        "_combat_sound_apply_button _combat_sound_combo _combat_sound_picker _combat_sound_search "
        "_combat_start_spin _combat_status _combat_blend_timing _combat_timeline _combat_timeline_scroll _combat_title _combat_value_edit "
        "_duration_sync_bar _duration_sync_dismiss_button _duration_sync_end_button "
        "_duration_sync_label _duration_sync_scale_button "
        "_timeline_hscroll _timeline_show_empty_box _timeline_unit_switch _timeline_zoom_in "
        "_timeline_zoom_label _timeline_zoom_reset _timeline_zoom_out _timeline_collapse_button"
    ),
    "edit": (
        "_clip_blend_note _facial_add _facial_browse_button _facial_browse_path _facial_clip_combo _facial_clip_search "
        "_facial_duration _facial_ease _facial_fade _facial_list _facial_play_motion _facial_remove "
        "_facial_start _facial_strength _mocap_fit_contacts_box _mocap_joint_limits_box "
        "_reach_joint_limits _reach_spine_give "
        "_advanced_edit_layers _advanced_edit_section _animation_editor_page _bridge_apply_blender_button _bridge_blender_status "
        "_bridge_edit_blender_button _clip_edit_add_button _clip_edit_body "
        "_clip_edit_export_button _clip_edit_picker_combo _clip_edit_picker_load_button "
        "_clip_edit_picker_search _clip_edit_picker_status _clip_edit_reset_button _clip_edit_scope_combo "
        "_clip_edit_status _clip_edit_target_button _clip_edit_target_label _clip_edit_title "
        "_clip_edit_undo_button _edit_distance _edit_hold _edit_mirror "
        "_edit_reverse _edit_show_ghosts _edit_show_paths _edit_speed _edit_trim_end "
        "_edit_trim_start _edit_yaw _export_animation_button _export_animation_menu "
        "_get_animation_actions _get_animation_button _get_animation_menu _join_add _join_blend _join_chain_strip _join_clip_combo "
        "_join_clip_search _join_list _join_move_down _join_move_up _join_remove _key_timeline "
        "_live_mocap_apply_button _live_mocap_calibrate_button _live_mocap_camera_combo "
        "_live_mocap_countdown_combo _live_mocap_detach_button _live_mocap_download_button "
        "_live_mocap_foot_lock_box _live_mocap_grip_box _live_mocap_in_spin _live_mocap_mirror_box "
        "_live_mocap_model_bar _live_mocap_model_status _live_mocap_out_spin _live_mocap_panel "
        "_live_mocap_preview _live_mocap_progress _live_mocap_record_button _live_mocap_retake_button "
        "_live_mocap_scrub_slider _live_mocap_set_in_button _live_mocap_set_out_button "
        "_live_mocap_smooth_label _live_mocap_smooth_slider _live_mocap_socket_hint _live_mocap_status "
        "_live_mocap_toggle_button _live_mocap_trim_summary _live_mocap_trim_widget "
        "_live_mocap_upper_box _live_mocap_weapon_combo "
        "_mocap_cleanup_widget _mocap_foot_lock_box "
        "_mocap_in_place_box _mocap_loop_spin _mocap_preserve_grip_box _mocap_smooth_label "
        "_mocap_smooth_slider _mocap_upper_body_box "
        "_new_length _pose_bone_box "
        "_pose_clear_bone _pose_copy_button _pose_gizmo_switch _pose_keys _pose_mirror_button "
        "_pose_move _pose_paste_button _pose_remove_key _pose_smooth _pose_turn "
        "_reach_clear _reach_end_box _reach_keep_angle _reach_keys _reach_move _reach_plant "
        "_reach_release _reach_remove_key _reach_weight _splice_add _splice_clip_combo "
        "_splice_clip_search _splice_list _splice_region _splice_remove _splice_weight"
    ),
    "armour": "",
    "replace": "",
    "timing": "_timing_filter _timing_measure _timing_move _timing_move_all _timing_plot _timing_status _timing_table",
    "mod": (
        "_discard_change_button _mod_author_edit _mod_empty _mod_list _mod_name_edit _mod_page "
        "_mod_version_edit _save_mod_button _save_result _save_to_dmm _save_to_folder "
        "_start_over_button"
    ),
    "advanced": (
        "_blend_advice _blend_durations _blend_space _blend_window "
        "_advanced_mode_buttons _advanced_page_box _advanced_tabs _behaviour_apply "
        "_blend_add_button _blend_box _blend_data _blend_path _blend_read_button _blend_rows "
        "_blend_status _blend_table _blend_columns "
        "_behaviour_badge _behaviour_disabled _behaviour_guide_button _behaviour_header "
        "_behaviour_page _behaviour_pending _behaviour_reset _behaviour_rig _behaviour_scalers "
        "_behaviour_section _behaviour_table _behaviour_value _behaviour_what _chain_detail "
        "_chain_off _chain_reset _chain_slider _chain_softer _chain_stiffer _chain_table "
        "_chain_value _chart_socket_box _chart_view _constraint_badge _constraint_guide_button "
        "_constraint_header _constraint_pending _constraints_page _behaviour_guide _constraints_guide _retarget_box "
        "_retarget_button _socket_clips_label _socket_clips_list"
    ),
}
_LAZY_TAB_ATTRS = {name: key for key, names in _LAZY_TAB_NAMES.items() for name in names.split()}

#: Re-exported: `window.py` is where these were, and tests and tabs import them from here.
_let_header_shrink = let_header_shrink
fit_popup = _fit_popup

class PlacementStudioWindow(
    StudioLoadingMixin, EditPanelMixin, AnimationTabMixin, PlaybackMixin, ClipBrowserMixin,
    CarryPickerMixin, ArmourPickerMixin, SecondaryMotionMixin, RigBehaviourMixin,
    RigTabsMixin, TaskPanelMixin, SaveModMixin, LiveMocapMixin, AnimationEditorMixin, TimingPanelMixin,
    CarryGuideMixin, MovesSpeedMixin, MotionCombatMixin, CombatInspectorMixin, BlendSpaceMixin, MovesBrowserMixin, QMainWindow
):
    """Read-only inspector for one character's socket placement."""

    loading_changed = Signal(bool)

    def __init__(self, baseline: Baseline, parent: Optional[QWidget] = None, *,
                 background_loading: bool = False, resident_source=None, services=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Motion & Combat")
        #: `motion_services.MotionServices` from the host app; None standalone.
        self._motion_services = services
        self.resize(1360, 860)

        self._baseline = baseline
        self._resident_source = resident_source
        self._session: Optional[PlacementSession] = None
        self._bindings: List[PlacementBinding] = []
        self._edits: Optional[EditSession] = None
        self._selected_socket = ""
        self._body_cache_model = ""
        self._body_mesh_cached = None
        # Weapon geometry by baseline path. Decoding it per frame dominated playback.
        self._weapon_mesh_cache: dict = {}
        # Skinned body/armour, loaded once per model; deformed per pose in `_refresh_meshes`.
        self._skinned_cache_model = ""
        self._skinned_meshes: list = []
        # Triangle indices never change with the pose; only the vertices do.
        self._skinned_faces: tuple = ()
        # One piece index per triangle, so worn pieces can be tinted apart.
        self._skinned_groups = None
        self._skinned_body_count = 0
        self._clipping_requested = False
        # Armour pieces chosen per slot, as archive paths.
        self._armour_choice: dict = {}
        self._clipping_report = None
        self._clipping_verdict = None
        self._clipping_checking = False
        self._clipping_context: tuple = ()
        self._clipping_token = 0
        self._blade_axis_cache: dict = {}
        self._body_problems: List[str] = []
        self._body_coverage = 0.0
        self._selected_part = ""
        self._local_blade_axis: Optional[Vec3] = None

        self._init_loading(background_loading)
        self._build_ui()
        self._load_models()
        self._start_armour_index()

    def _open_manual(self) -> None:
        """Open the app's manual at this tool's topic; the manual is translated and kept in step
        with the Wiki, which an in-tab glossary was not."""

        widget = self.parentWidget()
        while widget is not None:
            opener = getattr(widget, "show_documentation_dialog", None)
            if callable(opener):
                opener(topic_id="placement_studio")
                return
            widget = widget.parentWidget()
        self.statusBar().showMessage(
            "Open Help > Documentation > Motion & Combat in the main window.")

    # ── editing helpers ─────────────────────────────────────────────

    def _socket_file_of(self, socket_name: str) -> str:
        """Which file defines a socket — body sockets and child sockets live apart."""

        session = self._session
        if session is None:
            return ""
        placed = session.placed(socket_name)
        if placed is not None:
            return placed.socket.source_file
        weapon = session.weapon
        if weapon is not None and socket_name in weapon.sockets:
            return weapon.game_path
        return ""

    def _snap_step(self) -> float:
        return float(self._step_box.currentData() or 0.0)

    # ── construction ────────────────────────────────────────────────

    def _build_ui(self) -> None:
        self._model_box = QComboBox()
        self._model_box.setToolTip(tip("Character"))
        self._model_box.currentIndexChanged.connect(self._on_model_changed)
        self._weapon_box = QComboBox()
        self._weapon_box.setProperty("_i18n_composed_labels", True)
        self._weapon_box.setToolTip(
            "The weapon to show and work on. Its own attach points come with it, which is what "
            "lets it be aimed once you move it."
        )
        self._weapon_box.currentIndexChanged.connect(self._on_weapon_changed)

        self._show_bones = QCheckBox("Bones")
        self._show_bones.setToolTip("Draw the skeleton the character is built on.")
        self._show_bones.setChecked(True)
        self._show_labels = QCheckBox("Labels")
        self._show_labels.setToolTip("Name each attach point in the view.")
        self._show_labels.setChecked(True)
        self._show_unused = QCheckBox("Unused sockets")
        self._show_unused.setToolTip(
            "Also show attach points nothing hangs on yet: the spare places you could move "
            "something to."
        )
        # Off by default: they are the spare places you *could* move something to, and a
        # couple of them (a fishing-bobber start, a docking anchor) sit metres off the body
        # with a leader line back to it, which reads as geometry going wrong.
        self._show_unused.setChecked(False)
        self._show_meshes = QCheckBox("Meshes")
        self._show_meshes.setToolTip("Draw the body, its gear and the weapon, not just bones.")
        self._show_meshes.setChecked(True)
        self._solid_body = QCheckBox("Solid")
        self._solid_body.setToolTip(
            "Fill the body in instead of leaving it see-through, so you can tell what is in "
            "front of what."
        )
        self._reverse_orbit = QCheckBox("Reverse view drag")
        self._reverse_orbit.setToolTip(
            "Off: dragging turns the character the way the pointer moves. On: dragging moves "
            "the camera with the pointer instead, so the character turns the other way."
        )

        self._mesh_role_box = QComboBox()
        self._mesh_role_box.setToolTip(tip("Stowed and held"))
        # Held first, and the default: the question this tool answers is where a weapon sits
        # while it is being carried *and* what the hand does with it, and the held pose is the
        # one that shows both.
        self._mesh_role_box.addItem("in hand (held)", "held")
        self._mesh_role_box.addItem("put away (stowed)", "stowed")
        self._mesh_role_box.currentIndexChanged.connect(self._on_role_changed)

        # The part being worked on. Reachable in the tree too, but the tree groups by parent
        # bone, so finding one row of 71 meant knowing which bone carried it first.
        self._part_box = QComboBox()
        self._part_box.setProperty("_i18n_composed_labels", True)
        self._part_box.setToolTip(tip("Slot"))
        self._part_box.setMinimumWidth(230)
        self._part_box.currentIndexChanged.connect(self._on_part_box_changed)

        self._clipping_label = QLabel("Sinks into the body: not measured yet")
        self._clipping_label.setObjectName("HintLabel")
        self._clipping_label.setWordWrap(True)
        self._measure_clipping_button = QPushButton("Check for clipping")
        self._measure_clipping_button.setToolTip(
            tip("Clipping", "Checks the pose on screen only, ignores the gripping hand for held "
                            "items, and compares against the original game placement. Press it "
                            "again after moving the item or choosing another moment of an animation.")
        )
        self._measure_clipping_button.clicked.connect(self._request_clipping)

        self._build_carry_controls()
        fit_popup(self._mesh_role_box)
        _let_header_shrink(
            combos=(
                self._model_box, self._weapon_box, self._part_box,
                self._carry_box, self._mesh_role_box,
            ),
        )

        self._tree = QTreeWidget()
        self._tree.setHeaderLabels(["Attach point / Slot", "Detail"])
        ListColumns(self._tree, "attach_points", (0, 1), least={0: 20, 1: 16}, spare=1)
        self._tree.currentItemChanged.connect(self._on_tree_selection)

        self._viewport = SkeletonViewport()
        self._viewport.socket_clicked.connect(self._on_socket_clicked)
        self._viewport.surface_picked.connect(self._on_surface_picked)

        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        from cdmw.constants import DEFAULT_UI_LOG_FONT_SIZE
        from cdmw.ui.layout_metrics import clamp_font_points

        app = QApplication.instance()
        app_pt = app.font().pointSize() if app is not None and app.font().pointSize() > 0 else DEFAULT_UI_LOG_FONT_SIZE
        log_pt = clamp_font_points(QSettings().value("appearance/log_font_size", app_pt), default=app_pt)
        mono = QFont("Consolas")
        mono.setStyleHint(QFont.Monospace)
        mono.setPointSize(log_pt)
        self._mono_font = mono

        # Rich text, not plain: these two panels are read by scanning, and colour carrying
        # meaning is what makes a socket name or a warning findable in them.
        self._inspector = QTextBrowser()

        self._diff_view = QTextBrowser()

        self._build_edit_controls()
        header = self._build_header()

        # Under the view: GapPlot (Carry & Fit > Timing).
        self._view_footer = QVBoxLayout()
        self._view_footer.setContentsMargins(0, 0, 0, 0)

        # Full-left-pane bottom Sequencer Dock for Moves & Animation (CombatTimeline + KeyTimeline).
        self._sequencer_dock = QWidget()
        self._sequencer_dock.setObjectName("sequencerDock")
        self._sequencer_layout = QVBoxLayout(self._sequencer_dock)
        self._sequencer_layout.setSpacing(4)
        panel(self._sequencer_dock)
        self._sequencer_dock.setMinimumHeight(110)
        self._sequencer_dock.setVisible(False)

        from .task_start import StudioTabs, TaskPages, TaskStartPage

        self._lower = StudioTabs()
        self._lower.setObjectName("MotionCombatInspectorTabs")
        self._lower.setDocumentMode(True)
        self._lower.setProperty("pageTabs", True)
        self._lower.tabBar().setProperty("pageTabs", True)
        self._lower.tabBar().setDrawBase(False)
        # First, so every later listener on a tab change finds the page it is about built.
        self._lower.currentChanged.connect(self._realise_current_tab)
        self._lower.currentChanged.connect(lambda _index: self._sync_header_context())
        # The Sequencer Dock and GapPlot follow the open tab.
        self._lower.currentChanged.connect(lambda _index: self._sync_view_footer())
        self._lower.currentChanged.connect(lambda _index: self._reset_carry_edit_mode_if_left())
        # What loaders and other tabs write to while a tab is still closed exists from the
        # start; the rest of each tab is built when it is first opened (`_ensure_tab`).
        self._init_clip_state()
        self._init_timing_state()
        self._init_animation_editor_state()
        self._init_armour_state()
        self._init_mod_state()
        self._init_speed_state()
        self._init_combat_state()
        self._init_moves_browser_state()
        self._init_advanced_state()
        # Register "edit" before "animations" so callers can realise either independently.
        self._lazy_tab("edit", self._build_animation_editor_tab)
        tabs = (
            (self._build_carry_and_fit_tab(), "Carry && Fit",
             "Where the weapon hangs, fine-tuning its attach point, dressing in gear, replacing "
             "draws, and fixing hand-off timing."),
            (self._lazy_tab("animations", self._build_animation_tab), "Moves && Animation",
             "Browse playable movesets, all charts or raw clips, edit timeline events and "
             "speed, and pose or create animations."),
            (self._lazy_tab("mod", self._build_mod_tab), "Your mod",
             "Every change, and saving them as a mod for DMM."),
            (self._lazy_tab("advanced", lambda: self._build_advanced_tab(mono)), "Advanced",
             "Rig and charts: attach points, driven bones, rig behaviour, action charts, blend spaces "
             "and file changes."),
        )
        for index, (widget, label, tooltip) in enumerate(tabs):
            self._lower.addTab(widget, label)
            self._lower.setTabToolTip(index, tooltip)
        self._lazy_tabs_ready = True
        help_button = QToolButton()
        help_button.setObjectName("EditorToolButton")
        help_button.setText("?")
        help_button.setToolTip("Open the manual at Motion & Combat.")
        help_button.clicked.connect(self._open_manual)
        self._help_button = help_button
        # Beside Undo: the side panel's own row has room for its tabs only.
        self._header_guide_layout.addWidget(help_button)
        question = "What do you want to do?"
        self._task_start = TaskStartPage(question, (
            ("carry", "Carry a weapon differently",
             "Choose where a weapon hangs, try it with armour, and match its draws and timing.",
             "sword", self.show_carry_page),
            ("speed", "Change how fast moves are",
             "One factor for a whole set, or one for each kind of move.", "speed", self.show_speed_page),
            ("animate", "Edit or record an animation",
             "Change a clip, or make one from a webcam, a video, a motion capture file or Blender.",
             "motion", self.show_animate_page),
            ("events", "Edit a move's events",
             "Pick a move, then change its hits, parry windows, sounds and effects on the timeline.",
             "timeline", self.show_moves_page),
        ), more=(
            ("advanced", "Advanced: rig and charts",
             "Attach points, driven bones, rig behaviour, action charts, blend spaces and file changes.",
             "settings", self.show_advanced_page),
        ))
        # The tasks come first; opening any page, from here or from another tool, shows the tabs.
        self._side_stack = QStackedWidget()
        self._side_stack.setObjectName("motionCombatSide")
        self._side_stack.addWidget(self._task_start)
        self._task_pages = TaskPages(question, self._lower)
        self._task_pages.back_button.clicked.connect(lambda _checked=False: self.show_tasks())
        self._side_stack.addWidget(self._task_pages)
        panel(self._side_stack, padding=None)
        self._side_stack.setContentsMargins(4, 6, 4, 0)
        self._lower.page_opened.connect(lambda: self._side_stack.setCurrentWidget(self._task_pages))

        # Both rig panels need a four-second archive walk, so they load when first opened
        # rather than at startup, and re-target whenever the character changes. Their pages
        # join once Advanced is built (`_advanced_tab_built`).
        self._init_rig_tabs({}, (self._lower,))
        # The clip index is deferred the same way, and for the same reason.
        self._init_clip_tab()
        self._init_animation_editor()

        # The view, what it draws, and the clip playing in it, stacked in one column.
        centre = QWidget()
        centre_layout = QVBoxLayout(centre)
        centre_layout.setSpacing(6)
        panel(centre)
        centre_layout.addWidget(self._build_view_tools())
        centre_layout.addWidget(self._build_centre_view(self._viewport), 1)
        centre_layout.addLayout(self._view_footer)
        playback = self._build_playback_row()
        playback.layout().addWidget(self._build_show_button())
        centre_layout.addWidget(playback)

        # Minimum widths, not just initial sizes: without them the panes collapsed into
        # unreadable slivers whenever the window was resized.
        centre.setMinimumWidth(400)
        self._side_stack.setMinimumWidth(430)

        self._main_splitter = QSplitter(Qt.Vertical)
        self._main_splitter.setObjectName("motionCombatMainSplitter")
        self._main_splitter.addWidget(centre)
        self._main_splitter.addWidget(self._sequencer_dock)
        self._main_splitter.setChildrenCollapsible(False)
        self._main_splitter.setSizes([520, 220])
        self._main_splitter.setStretchFactor(0, 3)
        self._main_splitter.setStretchFactor(1, 1)

        self._body_splitter = QSplitter(Qt.Horizontal)
        self._body_splitter.setObjectName("motionCombatBodySplitter")
        self._body_splitter.addWidget(self._main_splitter)
        self._body_splitter.addWidget(self._side_stack)
        self._body_splitter.setChildrenCollapsible(False)
        self._body_splitter.setSizes([820, 500])
        self._body_splitter.setStretchFactor(0, 1)
        self._body_splitter.setStretchFactor(1, 0)
        # The pages' forms and lists fit in this width; a wider window is for the view.
        self._pages_beside_view = ListBesideView(self._body_splitter, 1, lambda: 500, view=0, share=0.38)

        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN, 0)
        layout.setSpacing(PANEL_GAP)
        layout.addWidget(header)
        self._workflow_guide = QLabel("")
        self._workflow_guide.setObjectName("HintLabel")
        self._workflow_guide.setWordWrap(True)
        self._workflow_guide.setVisible(False)
        layout.addWidget(self._workflow_guide)
        layout.addWidget(self._body_splitter, 1)
        self.setCentralWidget(central)
        self._lower.currentChanged.connect(lambda _index: self._update_workflow_guide())
        self._update_workflow_guide()
        self._sync_header_context()

        self.setStatusBar(QStatusBar())
        self.statusBar().setSizeGripEnabled(False)

        self._show_bones.toggled.connect(self._viewport.set_show_bones)
        self._show_labels.toggled.connect(self._viewport.set_show_labels)
        self._show_unused.toggled.connect(self._viewport.set_show_unused)
        self._show_meshes.toggled.connect(self._viewport.set_show_meshes)
        # Solid without Meshes draws nothing, which reads as "the armour did not load".
        # Turning one on implies the other.
        self._solid_body.toggled.connect(self._on_solid_toggled)
        reverse = self._mod_settings().value(_REVERSE_ORBIT, False, type=bool)
        self._reverse_orbit.setChecked(bool(reverse))
        self._viewport.set_orbit_follows_pointer(not reverse)
        self._reverse_orbit.toggled.connect(self._on_reverse_orbit_toggled)
        self._viewport.drag_finished.connect(self._settle_after_drag)

        reset = QAction("Reset view", self)
        reset.setShortcut("R")
        reset.triggered.connect(self._viewport.reset_view)
        self.addAction(reset)

    # ── tabs built on first open ────────────────────────────────────
    #
    # Building every tab up front was about 0.25 s of Qt work on the UI thread before the
    # window could paint, most of it for tabs a session may never open. A closed tab is a
    # placeholder; its page is built the first time it is shown, or the first time anything
    # reads one of its widgets (`__getattr__`), so a caller that was missed still gets the
    # page it expects rather than an AttributeError. Callers that run while a tab is closed
    # (loaders, the header, other tabs) check `_tab_built` instead and leave the work to the
    # tab's `_<key>_tab_built` hook.

    def _lazy_tab(self, key: str, builder) -> QWidget:
        placeholder = QWidget()
        self.__dict__.setdefault("_lazy_tabs", {})[key] = [builder, placeholder]
        self.__dict__.setdefault("_lazy_built", set())
        return placeholder

    def _tab_built(self, key: str) -> bool:
        tabs = self.__dict__.get("_lazy_tabs", {})
        return key not in tabs or key in self.__dict__.get("_lazy_built", ())

    def _tab_page(self, key: str) -> Optional[QWidget]:
        """The tab's page as `_lower` holds it now: the built page or its placeholder."""

        entry = self.__dict__.get("_lazy_tabs", {}).get(key)
        return entry[1] if entry is not None else None

    def _built_attr(self, name: str, default=None):
        """An attribute of a lazily built tab, or `default` while that tab is not built."""

        return self.__dict__.get(name, default)

    def _realise_current_tab(self, index: int) -> None:
        page = self._lower.widget(index)
        for key, (_builder, held) in self.__dict__.get("_lazy_tabs", {}).items():
            if held is page and key not in self._lazy_built:
                self._ensure_tab(key)
                return

    def _build_carry_and_fit_tab(self) -> QWidget:
        """Carry & Fit: Carry, Armour, Replace draws, and Hand-off Timing."""

        from PySide6.QtWidgets import QStackedWidget

        from . import ui_kit as kit

        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._carry_fit_switch = kit.Segmented((
            ("carry", "Carry", "Where the weapon hangs, fine-tuning its attach point, and checking the fit."),
            ("armour", "Armour", "Dress the character, to check an item against real gear."),
            ("replace", "Replace draws",
             "Give the weapon another weapon's draws and put-aways, to match where it hangs."),
            ("timing", "Timing",
             "When each draw and put-away swaps the weapon between the body and the hand."),
        ), pages=True)
        switch_row = kit.row(self._carry_fit_switch, stretch=True)
        switch_row.layout().setContentsMargins(4, 0, 4, 4)
        layout.addWidget(switch_row)
        self._carry_fit_stack = QStackedWidget()
        self._carry_fit_stack.addWidget(self._build_position_tab())
        self._carry_fit_stack.addWidget(self._lazy_tab("armour", self._build_armour_tab))
        self._carry_fit_stack.addWidget(self._lazy_tab("replace", self._build_replace_draws_page))
        self._carry_fit_stack.addWidget(self._lazy_tab("timing", self._build_handoff_timing_page))
        layout.addWidget(self._carry_fit_stack, 1)
        self._carry_fit_switch.changed.connect(self._on_carry_fit_page)
        self._carry_tab_page = page
        return page

    def _update_workflow_guide(self) -> None:
        guide = self.__dict__.get("_workflow_guide")
        if guide is None:
            return
        index = self._lower.currentIndex()
        if index == 0:
            sub = self._carry_fit_switch.value() if hasattr(self, "_carry_fit_switch") else "carry"
            if sub == "armour":
                guide.setText(
                    "Carry & Fit › Armour — Dress the character in real armour to inspect weapon clipping."
                )
            elif sub == "replace":
                guide.setText(
                    "Carry & Fit › Replace draws — Swap draw & sheathe clips to match where the weapon hangs."
                )
            elif sub == "timing":
                guide.setText(
                    "Carry & Fit › Timing — Measure and adjust when draws swap the weapon between body and hand."
                )
            else:
                guide.setText(
                    "Carry & Fit — Uses Character, Weapon, and Slot above. Pick a new carry spot or drag Move / Rotate / Tilt in the 3D view."
                )
        elif index == 1:
            switch = self.__dict__.get("_animation_switch")
            sub = switch.value() if switch is not None else "moves"
            if sub == "event":
                guide.setText(
                    "Moves & Animation › Event — Click any bar on the timeline below to inspect or retime it, or audition sounds."
                )
            elif sub == "animate":
                guide.setText(
                    "Moves & Animation › Animate — Pose bones, plant limbs, retime, mirror, join clips, or open in Blender alongside the timeline."
                )
            elif sub == "speed":
                guide.setText(
                    "Moves & Animation › Set Speed — Scale playback speed for an entire moveset, by move kind, or across listed sets."
                )
            else:
                guide.setText(
                    "Moves & Animation › Moves — Pick any playable moveset, boss/NPC chart, or raw .paa clip to preview and edit on the timeline below."
                )
        elif index == 2:
            guide.setText(
                "Your mod — Review every staged Carry, Moves & Animation, and Rig edit and save as one DMM mod folder."
            )
        else:
            guide.setText(
                "Advanced — Rig and charts: attach points, driven bones, rig scaling, raw action charts, and blend spaces."
            )
        help_button = self.__dict__.get("_help_button")
        if help_button is not None:
            tip_text = guide.text().strip()
            help_button.setToolTip(
                f"{tip_text}\n\nOpen the manual at Motion & Combat." if tip_text
                else "Open the manual at Motion & Combat."
            )

    def _on_carry_fit_page(self, value: str) -> None:
        if value in ("armour", "replace", "timing"):
            self._ensure_tab(value)
        idx = {"carry": 0, "armour": 1, "replace": 2, "timing": 3}.get(value, 0)
        self._carry_fit_stack.setCurrentIndex(idx)
        self._sync_view_footer()
        self._update_workflow_guide()

    def show_carry_page(self, value: str = "carry") -> None:
        self._lower.setCurrentWidget(self._carry_tab_page)
        self._carry_fit_switch.set_value(value)
        self._on_carry_fit_page(value)

    def show_tasks(self) -> None:
        """The first page again: what do you want to do?"""

        self._side_stack.setCurrentWidget(self._task_start)

    def show_moves_page(self) -> None:
        """Moves & Animation > Moves, where a move is picked before its events are edited."""

        self._ensure_tab("animations")
        self._lower.setCurrentWidget(self._tab_page("animations"))
        self._show_animation_page("moves")

    def show_advanced_page(self) -> None:
        self._ensure_tab("advanced")
        self._lower.setCurrentWidget(self._tab_page("advanced"))

    def show_armour_page(self) -> None:
        self.show_carry_page("armour")

    def _ensure_tab(self, key: str) -> None:
        """Build a tab's page now, in its placeholder's place, unless it is built already."""

        entry = self.__dict__.get("_lazy_tabs", {}).get(key)
        if entry is None or key in self._lazy_built:
            return
        builder, placeholder = entry
        # Marked first: a builder that asks for one of its own widgets before creating it
        # gets the AttributeError it always got, not a second build.
        self._lazy_built.add(key)
        try:
            page = builder()
        except BaseException:
            self._lazy_built.discard(key)
            raise
        tabs = self._lower
        index = tabs.indexOf(placeholder)
        if index < 0:
            # Nested sub-page (Armour/Replace/Timing inside Carry & Fit, or Animate inside Moves & Animation).
            stack = placeholder.parentWidget()
            if stack is not None:
                position = stack.indexOf(placeholder)
                showing = stack.currentWidget() is placeholder
                stack.insertWidget(position, page)
                stack.removeWidget(placeholder)
                if showing:
                    stack.setCurrentWidget(page)
            entry[1] = page
            placeholder.deleteLater()
            hook = getattr(self, f"_{key}_tab_built", None)
            if hook is not None:
                hook()
            self.sync_ui_font()
            return
        current = tabs.currentIndex()
        # The label and tooltip as they are now: translated, and carrying any count written
        # into them while the tab was closed.
        text, tooltip = tabs.tabText(index), tabs.tabToolTip(index)
        blocked = tabs.blockSignals(True)
        try:
            tabs.removeTab(index)
            tabs.insertTab(index, page, text)
            tabs.setTabToolTip(index, tooltip)
            tabs.setCurrentIndex(current)
        finally:
            tabs.blockSignals(blocked)
        entry[1] = page
        placeholder.deleteLater()
        hook = getattr(self, f"_{key}_tab_built", None)
        if hook is not None:
            hook()
        self.sync_ui_font()

    def sync_ui_font(self, ui_font=None, data_font=None) -> None:
        """Apply current app UI, data, and log fonts across loaded and lazy Placement Studio panes."""

        from PySide6.QtWidgets import QApplication
        from cdmw.ui.shell.theme_controller import (
            _apply_data_fonts_to_widget_tree,
            _apply_ui_fonts_to_widget_tree,
        )

        app = QApplication.instance()
        resolved_ui = ui_font or (QApplication.font("QWidget") if app is not None else self.font())
        resolved_data = data_font or (QApplication.font("QListView") if app is not None else self.font())
        _apply_ui_fonts_to_widget_tree(self, resolved_ui)
        _apply_data_fonts_to_widget_tree(self, resolved_data)

    def __getattr__(self, name: str):
        # Reached only when normal lookup fails, so a built tab's widgets cost nothing here.
        key = _LAZY_TAB_ATTRS.get(name)
        state = self.__dict__
        if (key is not None and state.get("_lazy_tabs_ready")
                and key not in state.get("_lazy_built", ())):
            self._ensure_tab(key)
            if name in state:
                return state[name]
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")

    def _on_role_changed(self, _index: int) -> None:
        """In hand or put away: redraw, and point Fine-tune at the matching attach point."""

        self._refresh_meshes()
        self._auto_select_attach_point(force=True)
        if self._tab_built("edit"):
            self._sync_live_weapon_hint()

    def _load_models(self) -> None:
        if self._background_loading:
            self._request_model()
            return
        from .session import KNOWN_MODELS
        models = PlacementSession.available_models(self._baseline)
        self._model_box.blockSignals(True)
        self._model_box.clear()
        for model in models:
            self._model_box.addItem(KNOWN_MODELS.get(model, model), model)
        self._model_box.blockSignals(False)
        if models:
            self._on_model_changed(0)

    def _reset_carry_edit_mode_if_left(self) -> None:
        carry_page = self.__dict__.get("_carry_tab_page")
        mode_box = self.__dict__.get("_mode_box")
        if carry_page is None or mode_box is None:
            return
        if self._lower.currentWidget() is not carry_page and str(mode_box.currentData() or "off") != "off":
            off_idx = mode_box.findData("off")
            if off_idx >= 0:
                mode_box.setCurrentIndex(off_idx)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt virtual
        super().showEvent(event)
        if getattr(self, "_archive_load_paused", False):
            self._archive_load_paused = False
            timer = getattr(self, "_archive_load_timer", None)
            if timer is not None and getattr(self, "_archive_load", None) is not None and not timer.isActive():
                timer.start(0)
        self._schedule_pending_ui_flush()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt virtual
        stop_playback = getattr(self, "_stop_playback", None)
        if callable(stop_playback):
            stop_playback()
        audition_task = self.__dict__.get("_audition_task")
        if audition_task is not None:
            audition_task.cancel()
        panel = self._built_attr("_audition_panel")
        if panel is not None and hasattr(panel, "stop"):
            panel.stop()
        timer = getattr(self, "_archive_load_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()
            self._archive_load_paused = True
        viewport = getattr(self, "_viewport", None)
        if viewport is not None:
            if hasattr(viewport, "pause_rendering"):
                viewport.pause_rendering()
            elif hasattr(viewport, "stop_rendering"):
                viewport.stop_rendering()
        if (
            getattr(self, "_live_mocap_active", False)
            or (getattr(self, "_live_mocap_owner", None) is not None and self._live_mocap_owner._thread is not None)
        ):
            self._stop_live_mocap(hide_panel=False, restore_pose=False)
        super().hideEvent(event)

    # ── model / weapon selection ────────────────────────────────────

    def _on_model_changed(self, _index: int) -> None:
        rig_task = getattr(self, "_rig_task", None)
        if rig_task is not None:
            rig_task.cancel()
        stop_playback = getattr(self, "_stop_playback", None)
        if callable(stop_playback):
            stop_playback()
        stop_carry = getattr(self, "_stop_carry_index", None)
        if callable(stop_carry):
            stop_carry(reset_button=True)
        self._carry_index = None
        self._carry_filter_zone = ""
        stop_swap = getattr(self, "_stop_swap", None)
        if callable(stop_swap):
            stop_swap()
        if getattr(self, "_foreign_rig", ""):
            self._foreign_rig = ""
            set_carry = getattr(self, "_set_carry_visible", None)
            if callable(set_carry):
                set_carry(True)
            set_back = getattr(self, "_set_foreign_back_visible", None)
            if callable(set_back):
                set_back(False)
        if (
            getattr(self, "_live_mocap_active", False)
            or getattr(self, "_live_mocap_scrub_solver", None) is not None
            or (getattr(self, "_live_mocap_owner", None) is not None and self._live_mocap_owner._thread is not None)
        ):
            self._stop_live_mocap(hide_panel=True, restore_pose=False)
            self._live_mocap_scrub_solver = None
        model = self._model_box.currentData()
        if not model:
            return
        if getattr(self, "_pending_chart_play", None) is None:
            # Picked by hand. A move that brings its own character along keeps its set open.
            self._show_character_movesets()
        if self._background_loading:
            self._request_model(model)
            return
        if self._session is None or self._session.model != model:
            self._armour_choice = {}
        self._session = PlacementSession.from_baseline(self._baseline, model)
        if self._edits is not None:
            self._session = self._session.with_edited_files(self._edits.current_files())

        # Charts and weapon files both belong to one character, and the archive index arrives
        # once — at startup, for whichever loaded first. Restarting the whole read, not the
        # charts alone, also stops a mid-read switch leaving the new body the old one's weapons.
        self._populate_armour()
        self._start_archive_content_load()
        self._populate_weapons(select_first=True)

    def _on_weapon_changed(self, _index: int) -> None:
        if self._session is None:
            return
        self._session.select_weapon(self._weapon_box.currentData())
        self._bindings = self._session.bindings()
        if self._edits is None:
            # One edit session spans the whole baseline, so switching weapon or character
            # never discards pending work.
            from .editing import session_from_baseline

            self._edits = session_from_baseline(self._baseline)
        self._populate_parts()
        self._refresh_scene()
        self._populate_tree()
        self._refresh_diff()
        self._refresh_edit_panel()
        self._refresh_animation()
        self._sync_rig_tabs()
        self._editor_follow_character()
        # A new weapon starts from the default choice of point again.
        self._adjust_explicit = False
        self._auto_select_attach_point(force=True)
        if self._tab_built("edit"):
            self._sync_live_weapon_hint()
        self._report_status()

    # ── part selection ──────────────────────────────────────────────

    def _populate_parts(self) -> None:
        """List the descriptor rows, each labelled with where it currently routes.

        Weapon rows first: they are what anyone opens this tool to move. The label carries the
        live routing so re-routing is visible in the very control used to pick the target.
        """

        session = self._session
        if session is None:
            return
        previous = self._part_box.currentData() or self._selected_part
        self._part_box.blockSignals(True)
        self._part_box.clear()

        def sort_key(binding: PlacementBinding):
            weapon_first = 0 if binding.part.category != "other" else 1
            return (weapon_first, binding.part_name)

        for binding in sorted(session.bindings(), key=sort_key):
            part = binding.part
            # Named the way a person would say it, with the game's own identifiers on hover:
            # `CD_MainWeapon_Sword_R -> Pelvis_L_Socket / RHand_Socket` is what the file holds,
            # and a modder comparing against a chart still needs it.
            route = socket_label(part.in_socket) if part.in_socket else "(nowhere)"
            raw_route = part.in_socket or "(none)"
            if part.out_socket and part.out_socket != part.in_socket:
                route += f" / {socket_label(part.out_socket)}"
                raw_route += f" / {part.out_socket}"
            self._part_box.addItem(
                f"{part_label(binding.part_name)} → {route}", binding.part_name
            )
            self._part_box.setItemData(
                self._part_box.count() - 1,
                f"{binding.part_name}\n{raw_route}",
                Qt.ToolTipRole,
            )

        # A previous choice is kept only while it still suits the weapon. Both characters have
        # a `CD_MainWeapon_Sword_R`, so switching to Damian's left-handed sword otherwise left
        # the right-hand row selected and the mismatch survived the very action meant to fix it.
        keep = bool(previous) and self._part_suits_weapon(previous)
        position = self._part_box.findData(previous) if keep else -1
        if position < 0:
            position = self._part_box.findData(self._default_part_name())
        self._part_box.setCurrentIndex(max(0, position))
        self._part_box.blockSignals(False)
        fit_popup(self._part_box)
        self._selected_part = str(self._part_box.currentData() or "")
        # Guarded: the parts dropdown is exercised on its own by a harness that builds no
        # carry control, and listing rows must not depend on a sibling widget existing.
        if hasattr(self, "_carry_box"):
            self._populate_carry_box()

    def _on_part_box_changed(self, _index: int) -> None:
        part_name = str(self._part_box.currentData() or "")
        if not part_name:
            return
        self._selected_part = part_name
        self._show_part(part_name)
        self._refresh_meshes()
        self._refresh_edit_panel()
        # The carry control follows the part, not the other way round.
        if hasattr(self, "_carry_box"):
            self._populate_carry_box()
        self._auto_select_attach_point(force=True)
        if self._tab_built("edit"):
            self._sync_live_weapon_hint()

    def _sync_part_box(self, part_name: str) -> None:
        """Reflect a tree selection in the dropdown without re-entering its handler."""

        position = self._part_box.findData(part_name)
        if position < 0:
            return
        self._part_box.blockSignals(True)
        self._part_box.setCurrentIndex(position)
        self._part_box.blockSignals(False)

    def _populate_weapons(self, *, select_first: bool = False) -> None:
        """Rebuild the weapon list, keeping the current choice when it survives.

        Called again once the archive scan lands, which is when the list grows from the
        eight pinned weapons to everything the game ships.
        """

        if self._session is None:
            return
        current = self._weapon_box.currentData()
        current_id = getattr(current, "weapon_id", None)
        weapons = self._session.weapons()
        self._weapon_box.blockSignals(True)
        self._weapon_box.clear()
        self._weapon_box.addItem("(none — body sockets only)", None)
        for weapon in weapons:
            if not self._weapon_has_mesh(weapon):
                continue
            self._weapon_box.addItem(weapon.label, weapon)
        restored = -1
        if current_id:
            for index in range(1, self._weapon_box.count()):
                if getattr(self._weapon_box.itemData(index), "weapon_id", None) == current_id:
                    restored = index
                    break
        self._weapon_box.blockSignals(False)
        fit_popup(self._weapon_box)
        if restored >= 0:
            self._weapon_box.setCurrentIndex(restored)
        elif select_first and self._weapon_box.count() > 1:
            self._weapon_box.setCurrentIndex(1)
        elif select_first:
            self._on_weapon_changed(0)

    def _refresh_scene(self) -> None:
        if self._session is None:
            return
        if self._background_loading and not self._ensure_meshes_prepared():
            return
        usage_map = self._session.usage_map()
        usage = {
            placed.name: usage_map[placed.name].total
            for placed in self._session.placed_sockets()
            if placed.name in usage_map
        }
        self._viewport.set_scene(self._session.hierarchy, self._session.placed_sockets(), usage)
        self._refresh_meshes()

    def _body_mesh(self):
        """Body proxy for the current model, loaded once and cached.

        Records *why* the proxy is unusable rather than failing quietly. A baseline that pinned
        an accessory instead of a body rendered as a couple of scraps and reported "no vertices
        inside the body" for every placement — a wrong answer that looked like a working one,
        because nothing in the UI distinguished "not clipping" from "nothing to clip against".
        """

        from .meshes import (
            MIN_BODY_COVERAGE,
            MeshError,
            body_coverage,
            body_mesh_paths,
            load_mesh,
            merge,
        )

        if self._session is None:
            return None
        model = self._session.model
        if self._body_cache_model == model:
            return self._body_mesh_cached
        pieces = []
        problems: List[str] = []
        paths = body_mesh_paths(self._baseline, model)
        if not paths:
            problems.append("no body armour mesh in the baseline")
        for path in paths:
            try:
                pieces.append(load_mesh(self._baseline.read(path), source_path=path))
            except MeshError as exc:
                problems.append(f"{path.rsplit('/', 1)[-1]}: {exc}")

        body = merge(pieces, name="body") if pieces else None
        coverage = body_coverage(body, self._session.hierarchy)
        if body is not None and coverage < MIN_BODY_COVERAGE:
            names = ", ".join(sorted(p.source_path.rsplit("/", 1)[-1] for p in pieces))
            problems.append(
                f"proxy spans only {coverage:.0%} of the rig ({names}) — re-extract the baseline"
            )
        self._body_cache_model = model
        self._body_mesh_cached = body
        self._body_problems = problems
        self._body_coverage = coverage
        return self._body_mesh_cached

    def _skinned_body(self):
        """Body and armour bound to the rig, loaded once per model.

        Separate from `_body_mesh`: that one merges static geometry for clipping checks and
        is correct at bind. This one follows the pose, which is the only way the silhouette
        means anything while a clip is playing.
        """

        from .skinning import load_skinned

        session = self._session
        if session is None or session.hierarchy is None:
            return []
        parsed = getattr(session.hierarchy, "parsed", None)
        if parsed is None:
            return []
        if self._skinned_cache_model == session.model:
            return self._skinned_meshes

        loaded = []
        for path in self._base_body_paths(session.model):
            try:
                mesh = load_skinned(self._archive_or_baseline(path), path, parsed)
            except Exception:  # noqa: BLE001 - a mesh that will not bind is simply skipped
                mesh = None
            if mesh is not None:
                loaded.append(mesh)
        # Everything loaded so far is the character itself. What follows is worn, and the
        # split is the only thing that lets the viewport tint a helmet apart from a head.
        self._skinned_body_count = len(loaded)
        # Armour comes from the archives: the pinned baseline holds only the two body
        # meshes, so every helmet, glove and cloak has to be read on demand.
        for path in sorted(self._armour_choice.values()):
            if not path:
                continue
            try:
                mesh = load_skinned(self._armour_bytes(path), path, parsed)
            except Exception:  # noqa: BLE001
                mesh = None
            if mesh is not None:
                loaded.append(mesh)
        self._skinned_cache_model = session.model
        self._skinned_meshes = loaded
        self._skinned_faces = ()
        self._skinned_groups = None
        return loaded

    def _base_body_paths(self, model: str) -> List[str]:
        """The bare figure the character starts as, before anything is worn.

        The nude body plus its head: hands with fingers, feet with toes, and a face. What the
        baseline pins instead is a coat and a pair of trousers, which left the figure with no
        extremities at all and made a coat the thing clipping was measured against.

        Falls back to the pinned meshes while the archive index is still building, and if this
        model has no anatomy indexed at all — a dressed body beats no body.
        """

        from .meshes import body_mesh_paths

        index = getattr(self, "_armour_index", None)
        if index is not None:
            paths = index.base_body(model)
            if paths:
                return paths
        return body_mesh_paths(self._baseline, model)

    def _archive_or_baseline(self, path: str) -> bytes:
        """Read a body mesh from wherever it lives — pinned, or out in the packages."""

        if path in self._baseline:
            return self._baseline.read(path)
        return self._armour_bytes(path)

    def _armour_bytes(self, path: str) -> bytes:
        """Read an armour mesh, from the baseline if pinned there, else the archives."""

        if path in self._baseline:
            return self._baseline.read(path)
        from .armour import read_armour

        return read_armour(path, getattr(self, "_armour_index", None))

    def _weapon_hand(self) -> str:
        """Which hand socket the selected weapon is authored for, or "" when it does not say."""

        weapon = self._weapon_box.currentData()
        if weapon is None:
            return ""
        stem = getattr(weapon, "weapon_id", "")
        while stem.endswith("_in"):
            stem = stem[: -len("_in")]
        if stem.endswith("_l"):
            return "LHand_Socket"
        if stem.endswith("_r"):
            return "RHand_Socket"
        return ""

    def _part_suits_weapon(self, part_name: str) -> bool:
        """Whether a part is held in the same hand the weapon is authored for."""

        hand = self._weapon_hand()
        if not hand:
            return True
        for binding in self._bindings:
            if binding.part_name == part_name:
                return binding.part.out_socket in ("", hand)
        return True

    def _default_part_name(self) -> str:
        """The row that matches the hand the selected weapon is actually for.

        This was `CD_MainWeapon_Sword_R` outright. Kliff's swords are all right-handed, so the
        two agreed by luck; Damian has a left-handed set as well, and picking one of those left
        the *right*-hand row selected. The result was the left-hand sword on screen while the
        animation drove the right arm — a hand reaching for nothing, which reads as the swap
        being broken rather than as the wrong row being edited.

        Matched on the socket the item is held in rather than on the part's name, because the
        name is not reliable: Damian's `CD_MainWeapon_Sword_R` is held in `RHand_Socket`, but
        it is the file suffix on the weapon that says which one you chose.
        """

        fallback = sword_row(b.part_name for b in self._bindings)
        weapon = self._weapon_box.currentData()
        if weapon is None:
            return fallback
        hand = self._weapon_hand()
        if not hand:
            return fallback
        stem = getattr(weapon, "weapon_id", "")
        while stem.endswith("_in"):
            stem = stem[: -len("_in")]
        stem = stem[:-2]
        # `cd_phw_01_sword_0001` -> `sword`. The kind has to match as well as the hand, or the
        # first right-handed row wins and that is the arrow.
        parts = stem.split("_")
        kind = parts[3].lower() if len(parts) > 3 else ""
        rows = [b for b in self._bindings if b.part.out_socket == hand]
        for binding in rows:
            if kind and kind in binding.part_name.lower():
                return binding.part_name
        return fallback

    def _weapon_has_mesh(self, weapon) -> bool:
        """Whether this weapon can actually be drawn, not merely placed.

        A weapon is offered because it has a socket file, and twelve of Kliff's have one with
        no mesh anywhere in the archives. Selecting those put a name in the header and nothing
        on screen, which reads as the viewport being broken rather than as the file being
        absent. They are left out instead.

        Only applied once the archive index has landed. Before that nothing outside the pinned
        baseline can be found, and filtering on that would empty the list.
        """

        from .meshes import weapon_mesh_paths

        entries = getattr(self, "_weapon_mesh_entries", None)
        if not entries:
            return True
        session = self._session
        model = session.model if session is not None else ""
        return any(
            path in self._baseline or path in entries
            for path in ([weapon.mesh_path] if getattr(weapon, 'mesh_path', '') else weapon_mesh_paths(weapon.weapon_id, model))
        )

    def _archive_bytes(self, path: str) -> bytes:
        """Any indexed asset: the pinned baseline first, then the packages."""

        if path in self._baseline:
            return self._baseline.read(path)
        entry = getattr(self, "_weapon_mesh_entries", {}).get(path)
        if entry is None:
            raise KeyError(path)
        from .armour import read_entry

        return read_entry(entry)

    def _invalidate_skinned(self) -> None:
        self._mesh_ready = self._mesh_requested = self._mesh_body_ready = None
        self._skinned_cache_model = ""
        self._skinned_meshes = []
        self._skinned_faces = ()
        self._skinned_groups = None

    def _posed_body(self):
        """The skinned body at the current pose, as viewport geometry."""

        from .skinning import deform, skin_matrices

        session = self._session
        meshes = self._skinned_body()
        if session is None or not meshes:
            return None
        parsed = getattr(session.hierarchy, "parsed", None)
        world = getattr(session, "pose_matrices", None)
        if parsed is None or world is None:
            return None
        try:
            matrices = skin_matrices(parsed, world)
        except Exception:  # noqa: BLE001 - fall back to the static proxy
            return None

        self._build_skinned_faces(meshes)

        import numpy as np

        posed = tuple(meshes)

        def skin():
            blocks = [deform(mesh, matrices) for mesh in posed]
            return np.concatenate(blocks) if len(blocks) > 1 else blocks[0]

        return PosedMesh(
            triangles=self._skinned_faces, groups=self._skinned_groups,
            compute=skin, pose_key=(tuple(map(id, posed)), matrices),
        )

    def _bind_body(self):
        """The same body-and-armour set at its rest pose, for when no clip is loaded.

        Armour was invisible until an animation was playing. `_posed_body` returns nothing
        without a loaded clip, and the static proxy it fell back to is built from
        `body_mesh_paths` alone — it has never known about the worn pieces. So picking a
        helmet changed the count in the Armour tab and nothing on screen.
        """

        import numpy as np

        meshes = self._skinned_body()
        if not meshes:
            return None
        self._build_skinned_faces(meshes)
        blocks = [mesh.rest[:, :3] for mesh in meshes]
        points = np.concatenate(blocks) if len(blocks) > 1 else blocks[0]
        return PosedMesh(
            points=points, triangles=self._skinned_faces, groups=self._skinned_groups
        )

    def _build_skinned_faces(self, meshes) -> None:
        """Triangle indices across the merged set, rebuilt only when the set changes."""

        if len(self._skinned_faces):
            return
        from tools.placement_studio.loading import build_skinned_faces

        body_count = int(getattr(self, "_skinned_body_count", len(meshes)))
        self._skinned_faces, self._skinned_groups = build_skinned_faces(meshes, body_count)

    def _refresh_meshes(self) -> None:
        """Place the weapon mesh at its attachment point and measure clipping.

        Everything here is optional: a missing mesh leaves the skeleton view fully usable,
        exactly as a missing native helper does elsewhere in the app.
        """

        from .meshes import (
            MeshError,
            interpret_clipping,
            load_mesh,
            matrices_close,
            measure_clipping_with_indices,
            weapon_mesh_path,
        )

        session = self._session
        if session is None:
            return
        if self._background_loading and not self._ensure_meshes_prepared():
            return
        # A posed body when a clip is loaded, the bind-pose proxy otherwise. The proxy is
        # still what clipping is measured against when nothing is playing.
        # Posed while a clip runs, at rest otherwise — but either way from the skinned set,
        # so worn armour is on the character whether or not anything is playing. The plain
        # proxy is only the last resort, and it is still what clipping measures against.
        body = self._posed_body() or self._bind_body() or self._body_mesh()
        weapon_mesh = None
        clipping: List[int] = []
        self._clipping_token += 1
        token = self._clipping_token
        self._clipping_report = None
        self._clipping_verdict = None
        self._clipping_checking = False
        self._clipping_context = ()
        clipping_task = getattr(self, "_clipping_task", None)

        # Follow the part the user selected. Guessing "the first sword row" silently picked
        # the left-hand row against a right-hand weapon mesh, which reported placement numbers
        # for a combination that does not exist.
        weapon = session.weapon
        # Selection and edit publication already refresh these immutable routing records.
        # Posing moves bones, not descriptor rows; resolving them again costs every frame.
        bindings = self._bindings
        # Bound before the weapon branch: with no weapon selected there is no mesh to load, and
        # reading it afterwards raised UnboundLocalError inside a Qt slot — which Qt swallows,
        # so the tab simply stopped updating instead of reporting anything.
        local = None
        matrix = None
        path = ""
        role = self._mesh_role_box.currentData() or "stowed"
        binding = next((b for b in bindings if b.part_name == self._selected_part), None)
        if binding is None:
            binding = next(
                (
                    b
                    for b in bindings
                    if same_part_name(b.part_name, SWORD_ROW) and not b.part.is_case_row
                ),
                None,
            )
        if weapon is not None and binding is not None:
            path = getattr(weapon, 'mesh_path', '') or weapon_mesh_path(weapon.weapon_id, session.model)
            if path in self._baseline or path in getattr(self, "_weapon_mesh_entries", {}):
                # Decoding this per frame cost ~32 ms and dominated playback. The geometry
                # is fixed; only the matrix that places it changes.
                if path in self._weapon_mesh_cache:
                    local = self._weapon_mesh_cache[path]
                else:
                    try:
                        local = load_mesh(self._archive_bytes(path), source_path=path)
                    except (MeshError, ValueError, KeyError):
                        local = None
                    self._weapon_mesh_cache[path] = local
                if local is not None:
                    socket = binding.part.in_socket if role == "stowed" else binding.part.out_socket
                    child = (
                        binding.part.in_child_socket
                        if role == "stowed"
                        else binding.part.out_child_socket
                    )
                    matrix = session.attachment_matrix(socket, child)
                    if matrix is not None:
                        weapon_mesh = local.transformed(matrix, name=local.name)

        local_axis = self._blade_axis(local) if local is not None else None
        placed_axis = (
            self._rotate_axis(local_axis, matrix)
            if (local_axis is not None and matrix is not None)
            else self._blade_axis(weapon_mesh)
        )
        self._viewport.set_meshes(body, weapon_mesh, clipping)
        self._viewport.set_blade_axis(placed_axis)
        self._local_blade_axis = local_axis

        if weapon_mesh is not None and body is not None and self._should_measure_clipping():
            context = (id(session), self._selected_part, path, role, token)
            posed = bool(session.posed)
            wearing_armour = any(bool(p) for p in getattr(self, "_armour_choice", {}).values())
            hand_mask = self._clipping_hand_mask(session, binding, role)
            orig_matrix = self._original_attachment_matrix(session, binding, role) if matrix is not None else None
            is_original = (
                matrices_close(matrix, orig_matrix)
                if (matrix is not None and orig_matrix is not None)
                else None
            )
            orig_weapon_mesh = (
                local.transformed(orig_matrix, name=local.name)
                if (local is not None and orig_matrix is not None and is_original is False)
                else None
            )
            if getattr(self, "_background_loading", False) and clipping_task is not None:
                self._clipping_checking = True
                self._clipping_context = context
                w_snap, b_snap = weapon_mesh, body
                orig_snap = orig_weapon_mesh

                def _measure(
                    cancelled,
                    _progress,
                    ctx=context,
                    w=w_snap,
                    b=b_snap,
                    orig_w=orig_snap,
                    mask=hand_mask,
                    r=role,
                    p=posed,
                    is_orig=is_original,
                    armour=wearing_armour,
                ):
                    if cancelled():
                        return None
                    report, inside = measure_clipping_with_indices(
                        w, b, excluded_body_vertices=mask
                    )
                    if cancelled():
                        return None
                    baseline_report = None
                    if orig_w is not None:
                        baseline_report, _ = measure_clipping_with_indices(
                            orig_w, b, excluded_body_vertices=mask
                        )
                        if cancelled():
                            return None
                    verdict = interpret_clipping(
                        report,
                        role=r,
                        posed=p,
                        is_original=is_orig,
                        baseline_report=baseline_report,
                        wearing_armour=armour,
                    )
                    return ctx, report, verdict, inside

                clipping_task.submit(_measure)
            else:
                report, clipping = measure_clipping_with_indices(
                    weapon_mesh, body, excluded_body_vertices=hand_mask
                )
                baseline_report = None
                if orig_weapon_mesh is not None:
                    baseline_report, _ = measure_clipping_with_indices(
                        orig_weapon_mesh, body, excluded_body_vertices=hand_mask
                    )
                verdict = interpret_clipping(
                    report,
                    role=role,
                    posed=posed,
                    is_original=is_original,
                    baseline_report=baseline_report,
                    wearing_armour=wearing_armour,
                )
                self._clipping_report = report
                self._clipping_verdict = verdict
                self._viewport.set_meshes(
                    body, weapon_mesh, clipping if verdict.highlight_clipping else []
                )
        elif clipping_task is not None:
            clipping_task.cancel()

        self._update_clipping_label()
        self._update_gizmo_anchor()

    def _original_attachment_matrix(self, session, binding, role: str):
        """Vanilla attachment matrix on the current skeleton pose, or None if unavailable."""

        edits = getattr(self, "_edits", None)
        if edits is None or session is None or session.hierarchy is None or binding is None:
            return None
        from .skeleton import invert_rigid, multiply

        part_source = binding.part.source_file
        orig_part = edits.original_part(part_source, binding.part_name) if part_source else None
        if orig_part is None:
            if not part_source or edits.original_bytes(part_source) is None:
                orig_part = binding.part
            else:
                return None

        orig_body_name = orig_part.in_socket if role == "stowed" else orig_part.out_socket
        orig_child_name = orig_part.in_child_socket if role == "stowed" else orig_part.out_child_socket
        if not orig_body_name:
            return None

        orig_body_socket = None
        placed_cur = session.placed(orig_body_name)
        if placed_cur is not None:
            sf = placed_cur.socket.source_file
            if sf and edits.original_bytes(sf) is not None:
                orig_body_socket = edits.original_socket(sf, orig_body_name)
            else:
                orig_body_socket = placed_cur.socket
        if orig_body_socket is None:
            seen_files = set()
            for sock in session.body_sockets():
                sf = sock.source_file
                if not sf or sf in seen_files:
                    continue
                seen_files.add(sf)
                if edits.original_bytes(sf) is not None:
                    orig_body_socket = edits.original_socket(sf, orig_body_name)
                    if orig_body_socket is not None:
                        break
        if orig_body_socket is None:
            return None

        placed_orig = session.hierarchy.place(orig_body_socket)
        orig_child_socket = None
        if orig_child_name and session.weapon is not None:
            weapon_path = session.weapon.game_path
            if weapon_path and edits.original_bytes(weapon_path) is not None:
                orig_child_socket = edits.original_socket(weapon_path, orig_child_name)
            else:
                orig_child_socket = session.weapon.sockets.get(orig_child_name)
        if orig_child_socket is None:
            return placed_orig.world_matrix
        return multiply(
            invert_rigid(orig_child_socket.rotation, orig_child_socket.translation),
            placed_orig.world_matrix,
        )

    def _clipping_hand_mask(self, session, binding, role: str):
        """Boolean mask over skinned-body vertices for the gripping hand when held."""

        if role != "held" or session is None or binding is None or session.hierarchy is None:
            return None
        from .meshes import gripping_hand_vertex_mask

        placed_socket = session.placed(binding.part.out_socket)
        if placed_socket is None or placed_socket.bone is None:
            return None
        return gripping_hand_vertex_mask(
            getattr(self, "_skinned_meshes", ()),
            session.hierarchy,
            placed_socket.bone.name,
        )

    def _should_measure_clipping(self) -> bool:
        """On request only.

        It used to run live whenever no clip was loaded, which was affordable while the body
        was a 5,379-triangle coat. Against a real 28,316-triangle anatomy the ray cast is 5.5
        million triangle tests — 6.2 s — and it ran on every mesh refresh, so changing
        character or weapon stalled for six seconds to measure something nobody had asked for.

        The button says what it does: `Check Fit/Clipping`, and its tooltip already says it
        checks this frame only and wants pressing again after a move.
        """

        if self._playhead_moving():
            return False
        if self._clipping_requested:
            self._clipping_requested = False
            return True
        return False

    def _request_clipping(self) -> None:
        self._clipping_requested = True
        self._refresh_meshes()

    def _clipping_ready(self, value, error: str) -> None:
        self._clipping_checking = False
        if error or value is None:
            self._update_clipping_label()
            return
        context, report, verdict, inside = value
        if context != getattr(self, "_clipping_context", ()):
            return
        self._clipping_report = report
        self._clipping_verdict = verdict
        self._viewport.set_meshes(
            self._viewport._body,
            self._viewport._weapon,
            inside if verdict.highlight_clipping else [],
        )
        self._update_clipping_label()

    def _on_reverse_orbit_toggled(self, checked: bool) -> None:
        self._viewport.set_orbit_follows_pointer(not checked)
        self._mod_settings().setValue(_REVERSE_ORBIT, bool(checked))

    def _on_solid_toggled(self, checked: bool) -> None:
        self._viewport.set_solid(bool(checked))
        if checked and not self._show_meshes.isChecked():
            self._show_meshes.setChecked(True)

    def _ensure_meshes_visible(self) -> None:
        """Called when geometry is chosen: silently hidden meshes look like a failed load."""

        if not self._show_meshes.isChecked():
            self._show_meshes.setChecked(True)

    def _blade_axis(self, placed_weapon) -> Optional[Vec3]:
        """The placed item's long axis in world space, for tilt.

        Taken from the geometry rather than assumed: the mesh's longest extent is the blade, and
        after placement that direction is what "roll" should spin about.
        """

        import math

        if placed_weapon is None or placed_weapon.empty:
            return None
        cache = getattr(self, "_blade_axis_cache", None)
        vertices = placed_weapon.vertices
        if cache is not None:
            held = cache.get(id(vertices))
            if held is not None and held[0] is vertices:
                return held[1]
        low, high = placed_weapon.bounds()
        spans = (high.x - low.x, high.y - low.y, high.z - low.z)
        axis: Optional[Vec3] = None
        if max(spans) > 1e-6:
            # Endpoints along the longest world axis give the direction without needing local space.
            index = spans.index(max(spans))
            pick = (lambda v: v.x, lambda v: v.y, lambda v: v.z)[index]
            lo = min(vertices, key=pick)
            hi = max(vertices, key=pick)
            dx, dy, dz = hi.x - lo.x, hi.y - lo.y, hi.z - lo.z
            length = math.sqrt(dx * dx + dy * dy + dz * dz)
            if length > 1e-9:
                axis = Vec3(dx / length, dy / length, dz / length)
        if cache is not None:
            if len(cache) > 16:
                cache.clear()
            cache[id(vertices)] = (vertices, axis)
        return axis

    @staticmethod
    def _rotate_axis(axis: Vec3, matrix) -> Optional[Vec3]:
        import math

        dx = axis.x * matrix[0] + axis.y * matrix[4] + axis.z * matrix[8]
        dy = axis.x * matrix[1] + axis.y * matrix[5] + axis.z * matrix[9]
        dz = axis.x * matrix[2] + axis.y * matrix[6] + axis.z * matrix[10]
        length = math.sqrt(dx * dx + dy * dy + dz * dz)
        if length <= 1e-9:
            return None
        return Vec3(dx / length, dy / length, dz / length)

    def _update_gizmo_anchor(self) -> None:
        """Anchor the rotation rings: a body socket's own position, else the attachment point."""

        viewport = getattr(self, "_viewport", None)
        if viewport is not None and (
            (hasattr(viewport, "_bone_gizmo_active") and viewport._bone_gizmo_active())
            or (getattr(viewport, "_bone_picking", False) and getattr(viewport, "_picked_bone", ""))
        ):
            return
        session = self._session
        if session is None or not self._selected_socket:
            self._viewport.set_gizmo_anchor(None)
            return
        placed = session.placed(self._selected_socket)
        if placed is not None:
            self._viewport.set_gizmo_anchor(placed.world_position)
            return
        # The item's own point: draw where the item actually ends up, for the slot and the way
        # it is shown, which is also the frame a turn of it is applied in.
        body = self._attached_body_socket(self._selected_socket)
        self._viewport.set_gizmo_anchor(
            session.attachment_point(body, self._selected_socket) if body else None
        )

    def _update_clipping_label(self) -> None:
        # A broken proxy outranks the clipping number, because the number is derived from it and
        # would otherwise read as a confident "no clipping".
        if self._body_problems:
            text = "Body could not be measured: " + "; ".join(self._body_problems[:2])
            health_state = "stale"
        else:
            report = self._clipping_report
            if getattr(self, "_clipping_checking", False):
                text = "Checking clipping..."
                health_state = ""
            elif report is None:
                text = "Sinks into the body: press Check for clipping"
                health_state = ""
            else:
                from .meshes import interpret_clipping

                verdict = getattr(self, "_clipping_verdict", None)
                if verdict is None:
                    verdict = interpret_clipping(report)
                subject = self._selected_part or sword_row(b.part_name for b in self._bindings)
                text = f"{subject}: {verdict.message}"
                health_state = verdict.health_state
        self._clipping_label.setText(text)
        if str(self._clipping_label.property("healthState") or "") != health_state:
            self._clipping_label.setProperty("healthState", health_state)
            self._clipping_label.style().unpolish(self._clipping_label)
            self._clipping_label.style().polish(self._clipping_label)
            self._clipping_label.update()

    def _report_status(self) -> None:
        """The idle status line.

        Leads with what to do rather than with counts. "72/74 rows fully resolved" is the
        first thing a modder reads on opening the tool, and it answers a question nobody has
        yet asked; the counts stay, after the sentence that says where to start.
        """

        if self._session is None:
            return
        message = (
            "Choose what you want to do on the right. Everything you change is saved together under Your mod."
        )
        note = getattr(self._baseline, "note", "")
        if note:
            message = f"{note}  {message}"
        self.statusBar().showMessage(message)
        # The counts are for whoever is checking the rig, not for someone starting out.
        report = self._session.report()
        detail = (f"{self._session.summary()}\n{report.resolved_count}/{len(report.bindings)} "
                  f"slots fully resolved")
        if self._session.warnings:
            detail += f"\n{len(self._session.warnings)} warning(s)"
        self.statusBar().setToolTip(detail)

    # ── tree ────────────────────────────────────────────────────────

    def _populate_tree(self) -> None:
        self._tree.blockSignals(True)
        self._tree.clear()
        if self._session is None:
            self._tree.blockSignals(False)
            return

        placed = {p.name: p for p in self._session.placed_sockets()}
        # Group by parent bone: that is the axis the rig actually organises sockets along.
        by_bone: Dict[str, List[str]] = {}
        for name, item in placed.items():
            by_bone.setdefault(item.bone.name if item.bone else "(world space)", []).append(name)

        for bone_name in sorted(by_bone):
            bone_item = QTreeWidgetItem([bone_name, f"{len(by_bone[bone_name])} socket(s)"])
            self._tree.addTopLevelItem(bone_item)

            for socket_name in sorted(by_bone[bone_name]):
                usage = self._session.usage(socket_name)
                friendly_socket = socket_label(socket_name)
                display_socket = (
                    f"{friendly_socket} ({socket_name})"
                    if friendly_socket and friendly_socket != socket_name
                    else socket_name
                )
                socket_item = QTreeWidgetItem([display_socket, usage.roles()])
                socket_item.setData(0, _ROLE_SOCKET, socket_name)
                socket_item.setToolTip(0, socket_name)
                if usage.empty:
                    self._mark_unused(socket_item)
                bone_item.addChild(socket_item)

                for part_name in sorted(set(usage.stowed) | set(usage.held) | set(usage.child_offset)):
                    roles = []
                    if part_name in usage.stowed:
                        roles.append("stowed")
                    if part_name in usage.held:
                        roles.append("held")
                    if part_name in usage.child_offset:
                        roles.append("child")
                    friendly_part = part_label(part_name)
                    display_part = (
                        f"{friendly_part} ({part_name})"
                        if friendly_part and friendly_part != part_name
                        else part_name
                    )
                    part_item = QTreeWidgetItem([display_part, "+".join(roles)])
                    part_item.setData(0, _ROLE_PART, part_name)
                    part_item.setToolTip(0, part_name)
                    socket_item.addChild(part_item)

        # The selected weapon's own child sockets. They have no world position — they are
        # item-local offsets — so they hang off the weapon rather than a bone. Without this
        # node they are unreachable, yet they are what controls the *held* orientation, since
        # RHand_Socket carries an identity rotation.
        weapon = self._session.weapon
        if weapon is not None:
            child_root = QTreeWidgetItem(
                [f"{weapon.weapon_id}", f"{len(weapon.sockets)} child socket(s)"]
            )
            self._tree.addTopLevelItem(child_root)
            for socket in sorted(weapon.sockets.values(), key=lambda s: s.name):
                usage = self._session.usage(socket.name)
                item = QTreeWidgetItem([socket.name, usage.roles()])
                item.setData(0, _ROLE_SOCKET, socket.name)
                if usage.empty:
                    self._mark_unused(item)
                child_root.addChild(item)

        # Rows routed to a socket nothing defines: vanilla really does contain these.
        report = self._session.report()
        if report.missing_body_sockets:
            dangling = QTreeWidgetItem(
                ["(undefined sockets)", f"{len(report.missing_body_sockets)} row(s)"]
            )
            dangling.setBackground(0, cell_tint("warning"))
            self._tree.addTopLevelItem(dangling)
            for part_name, gaps in sorted(report.missing_body_sockets.items()):
                child = QTreeWidgetItem([part_name, ", ".join(gaps)])
                child.setData(0, _ROLE_PART, part_name)
                child.setBackground(0, cell_tint("warning"))
                dangling.addChild(child)

        self._tree.blockSignals(False)

    def _mark_unused(self, item: QTreeWidgetItem) -> None:
        """An attach point nothing uses is written in the theme's dimmed text colour."""

        item.setForeground(0, self._tree.palette().brush(QPalette.Disabled, QPalette.Text))

    def _on_tree_selection(self, current: Optional[QTreeWidgetItem], _previous) -> None:
        if current is None or self._session is None:
            return
        socket_name = current.data(0, _ROLE_SOCKET)
        part_name = current.data(0, _ROLE_PART)
        if socket_name:
            self._selected_socket = socket_name
            self._viewport.set_selected(socket_name)
            self._viewport.set_attachments({})
            self._inspector.setHtml(inspector_html(self._describe_socket(socket_name)))
            self._update_gizmo_anchor()
        elif part_name:
            self._selected_part = part_name
            self._sync_part_box(part_name)
            self._show_part(part_name)
            self._refresh_meshes()
        else:
            self._selected_socket = ""
            self._viewport.set_selected("")
            self._inspector.setHtml(inspector_html(""))
        self._refresh_edit_panel()

    def _select_socket(self, socket_name: str) -> None:
        """Viewport click -> select the matching tree row."""

        for index in range(self._tree.topLevelItemCount()):
            top = self._tree.topLevelItem(index)
            for child_index in range(top.childCount()):
                child = top.child(child_index)
                if child.data(0, _ROLE_SOCKET) == socket_name:
                    self._tree.setCurrentItem(child)
                    self._tree.scrollToItem(child)
                    return
        self._selected_socket = socket_name
        self._viewport.set_selected(socket_name)
        self._inspector.setHtml(inspector_html(self._describe_socket(socket_name)))
        self._refresh_edit_panel()
        self._update_gizmo_anchor()

    # ── inspector ───────────────────────────────────────────────────

    def _describe_socket(self, socket_name: str) -> str:
        from .inspector import describe_socket

        return describe_socket(self._session, socket_name)

    def _show_part(self, part_name: str) -> None:
        from .inspector import describe_part

        session = self._session
        if session is None:
            return
        binding = next((b for b in self._bindings if b.part_name == part_name), None)
        if binding is None:
            self._inspector.setHtml(inspector_html(f"No descriptor row named {part_name}"))
            return
        points = session.binding_points(binding)
        self._viewport.set_attachments(points)
        self._viewport.set_selected(binding.part.in_socket)
        self._inspector.setHtml(inspector_html(describe_part(session, binding, points)))

def launch(baseline: Optional[Baseline] = None) -> int:
    """Open the window. Returns the Qt exit code."""

    import sys

    from PySide6.QtWidgets import QApplication
    from cdmw.ui.display_scaling import ensure_app_display_scaling

    if baseline is not None:
        resolved = baseline
    else:
        from .corpus import refresh_baseline

        resolved = refresh_baseline(Baseline.load(), on_log=print).baseline
    app = QApplication.instance() or QApplication(sys.argv)
    ensure_app_display_scaling(app)
    window = PlacementStudioWindow(resolved, background_loading=True)
    window.show()
    return app.exec()
