"""Promoted Live Edit records applied in the studios, and the Mesh Editor geometry / move-speed previews."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import contextlib
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QComboBox, QLabel

from cdmw.domain.live_link import promotion as R
from cdmw.domain.live_link import protocol as P
from cdmw.services import live_link_service as S
from cdmw.ui.live_link import hub as hub_module
from cdmw.ui.live_link import studio_apply as A
from cdmw.ui.live_link import studio_previews as SP
from cdmw.ui.live_link.hub import live_link_hub
from tests.test_live_link_service import status_doc
from tests.test_live_link_ui import wait_until

ITEM = {"slot": "MainHand", "item_key": "240026", "name": "Sword", "archive_path": "character/model/weapon/sword_0039.pac",
        "source_hash": "0123456789abcdef"}
TWEAKS = {
    "placement": {"profile": 0, "position": [0.01, 0.02, 0.03], "degrees": [0.0, 0.0, 90.0], "scale": 1.5},
    "material": {"emissive_enabled": True, "emissive_color_override": True, "emissive_multiplier": 2.0,
                 "emissive_tint": [1.0, 0.25, 0.0], "smoothness": 0.4},
    "transparency": {"modes": [0, 8, 6, 7]},
    "carry": {"draw_destination": 2, "stow_destination": 8},
    "effect": {"enabled": True, "id": "ab" * 16, "reference": "fx_fire.level.effect", "stem": "fx_fire",
               "position": [0, 0.1, 0], "degrees": [0, 0, 0], "scale": 2},
    "speed": {"path": "actionchart/player/run.paac", "chart": "upperaction/run", "rate_factor": 1.25,
              "factors": {"character/action/player/run_f.paa": 1.5}},
}


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def fresh_hub(app):
    hub_module._reset_for_tests()
    yield
    hub_module._reset_for_tests()
    app.processEvents()


def record() -> R.PromotionRecord:
    return R.parse_document(R.from_live(ITEM, TWEAKS).dumps())


def test_the_record_keeps_stem_and_clip_factors_and_maps_carry_sockets() -> None:
    first = record()
    assert first.sections["effect"]["stem"] == "fx_fire"
    assert first.sections["speed"]["factors"] == {"character/action/player/run_f.paa": 1.5}
    commands, kept_only = R.preview_commands(first)
    assert ("effect_apply", {"stem": "fx_fire", "layer_id": "ab" * 16}) in commands
    assert ("speed_live", {"path": "actionchart/player/run.paac", "factors": {"character/action/player/run_f.paa": 1.5},
                           "rate_factor": 1.25}) in commands
    assert kept_only == ("carry destinations (Motion & Combat sets them; Live Edit's Carry page in the game)",)
    for op, args in commands:
        command = {"format": P.FORMAT, "kind": "command", "id": "1" * 32, "token": "2" * 32, "session_epoch": "1",
                   "op": op, "deadline_tick": 10, "source_hash": "", "build": {"paver": "", "exe_size": 0}, "args": args}
        assert P.check("command", command).ok, (op, args)
    assert R.carry_socket(2) == "LHand_Socket" and R.carry_socket(8) == "Spine2_B_MainWeapon_Socket"
    assert R.carry_socket(0) == "" and R.carry_socket(40) == "" and R.carry_socket("x") == ""
    with pytest.raises(R.PromotionError):
        R.from_live(ITEM, {"speed": {"path": "a.paac", "rate_factor": 1, "factors": {"C:/x.paa": 1}}})


# --- Create New Item ----------------------------------------------------------------------------

class NewItemController(QObject):
    template_changed = Signal(object)

    def __init__(self, template_key=None):
        super().__init__()
        self.draft = SimpleNamespace(template_key=template_key)
        self.snapshot = object()
        self.placements, self.effects = [], []

    def set_model_placement(self, placement):
        self.placements.append(placement)

    def commit_effect_workspace(self, state):
        self.effects.append(state)
        return True


def test_create_new_item_takes_the_placement_and_the_effect(app) -> None:
    controller = NewItemController(240026)
    lines = A.apply_new_item_values(controller, record())
    placement = controller.placements[0]
    assert placement.offset == (0.01, 0.02, 0.03) and placement.rotation == (0.0, 0.0, 90.0) and placement.scale == (1.5,) * 3
    effect = controller.effects[0]
    assert (effect.stem, effect.scale, effect.offset) == ("fx_fire", 2.0, (0.0, 0.1, 0.0))
    assert any("Motion & Combat" in line for line in lines) and any("Moves & Speed" in line for line in lines)


def test_create_new_item_applies_once_its_template_is_read(app) -> None:
    controller = NewItemController(None)

    class Workflow(QObject):
        def __init__(self):
            super().__init__()
            self.controller = controller
            self.prefilled = []

        def prefill_template(self, key):
            self.prefilled.append(key)

    workflow = Workflow()
    window = SimpleNamespace(_tool_widgets_by_key={"new_item_studio": workflow}, _activate_tool_key=lambda key: None)
    done = []
    message = A.apply_to_new_item(window, record(), done.append)
    assert "reading template 240026" in message and workflow.prefilled == [240026] and not done
    controller.template_changed.emit(None)  # Another template: nothing yet.
    assert not done
    controller.draft.template_key = 240026
    controller.template_changed.emit(None)
    assert done and controller.placements and controller.effects


# --- Placement & Animations ---------------------------------------------------------------------

def test_placement_routes_the_hands_carries_the_stowed_side_and_moves_the_child_socket(app) -> None:
    from tools.placement_studio.model import Quat, Socket, Vec3

    class Edits:
        def __init__(self):
            self.calls, self.steps = [], 0
            self.sockets = {("weapon.xml", "Blade_ChildSocket"): Socket("Blade_ChildSocket", translation=Vec3(0.1, 0, 0))}

        def socket(self, path, name):
            return self.sockets.get((path, name))

        @contextlib.contextmanager
        def undo_step(self):
            self.steps += 1
            yield

        def set_rotation_quaternion(self, path, name, value):
            self.calls.append(("rotation", name, value))

        def set_translation(self, path, name, value):
            self.calls.append(("translation", name, value))

    def box(*items):
        widget = QComboBox()
        for text, data in items:
            widget.addItem(text, data)
        return widget

    studio = SimpleNamespace()
    studio._session = SimpleNamespace(bindings=lambda: [SimpleNamespace(
        part_name="Blade", part=SimpleNamespace(out_child_socket="Blade_ChildSocket", in_child_socket=""))])
    studio._edits = Edits()
    studio._weapon_box = box(("Axe", "a"), ("Sword", "s"))
    studio._part_box = box(("Blade", "Blade"))
    studio._selected_part = "Blade"
    studio._mesh_role_box = box(("Held", "held"), ("Stowed", "stowed"))
    studio._carry_box = box(("Spine2_B_MainWeapon_Socket", "Spine2_B_MainWeapon_Socket"))
    studio._carry_plan = SimpleNamespace(blocked=False, changes_anything=True)
    studio._carry_plan_label = QLabel("")
    studio.routed, studio.carried, studio.after = [], [], []
    studio._route_selected_part_to = lambda name: studio.routed.append((studio._mesh_role_box.currentData(), name))
    studio._on_carry_move_clicked = lambda: studio.carried.append(studio._carry_box.currentText())
    studio._socket_file_of = lambda name: "weapon.xml"
    studio._after_edit = lambda: studio.after.append(True)
    window = SimpleNamespace(_tool_widgets_by_key={"placement_studio": SimpleNamespace(_studio=studio)},
                             _activate_tool_key=lambda key: None)
    lines = A.apply_to_placement(window, record())
    assert studio._weapon_box.currentText() == "Sword"
    assert studio.routed == [("held", "LHand_Socket")] and studio.carried == ["Spine2_B_MainWeapon_Socket"]
    assert studio._edits.steps == 1 and studio.after == [True]
    (_, _, rotation), (_, _, translation) = studio._edits.calls
    assert translation == Vec3(0.11, 0.02, 0.03)
    assert rotation.angle_to(Quat.from_euler_degrees(0, 0, 90)) < 1e-3
    assert any("scale has no socket field" in line for line in lines)
    studio._weapon_box = box(("Axe", "a"))
    assert "lists no weapon" in A.apply_to_placement(window, record())[0]


def test_placement_baseline_key_remains_stable_across_after_edit(app) -> None:
    from tools.placement_studio.model import Socket, Vec3

    class Edits:
        def __init__(self):
            self.sockets = {("weapon.xml", "Blade_ChildSocket"): Socket("Blade_ChildSocket", translation=Vec3(0.1, 0, 0))}

        def socket(self, path, name):
            return self.sockets.get((path, name))

        @contextlib.contextmanager
        def undo_step(self):
            yield

        def set_rotation_quaternion(self, path, name, value):
            cur = self.sockets[(path, name)]
            self.sockets[(path, name)] = Socket(cur.name, cur.parent_bone, value, cur.translation)

        def set_translation(self, path, name, value):
            cur = self.sockets[(path, name)]
            self.sockets[(path, name)] = Socket(cur.name, cur.parent_bone, cur.rotation, value)

    def box(*items):
        widget = QComboBox()
        for text, data in items:
            widget.addItem(text, data)
        return widget

    studio = SimpleNamespace()
    studio._session = SimpleNamespace(
        model="1_phm",
        bindings=lambda: [SimpleNamespace(
            part_name="Blade", part=SimpleNamespace(out_child_socket="Blade_ChildSocket", in_child_socket=""))]
    )
    studio._edits = Edits()
    studio._weapon_box = box(("Sword", "s"))
    studio._part_box = box(("Blade", "Blade"))
    studio._selected_part = "Blade"
    studio._mesh_role_box = box(("Held", "held"))
    studio._carry_box = box(("Pelvis_L_Socket", "Pelvis_L_Socket"))
    studio._carry_plan = SimpleNamespace(blocked=False, changes_anything=False)
    studio._carry_plan_label = QLabel("")
    studio._route_selected_part_to = lambda name: None
    studio._on_carry_move_clicked = lambda: None
    studio._socket_file_of = lambda name: "weapon.xml"
    studio._after_edit = lambda: None
    window = SimpleNamespace(_tool_widgets_by_key={"placement_studio": SimpleNamespace(_studio=studio)},
                             _activate_tool_key=lambda key: None)
    A.apply_to_placement(window, record())
    first_t = studio._edits.socket("weapon.xml", "Blade_ChildSocket").translation
    A.apply_to_placement(window, record())
    second_t = studio._edits.socket("weapon.xml", "Blade_ChildSocket").translation
    # Second apply with same live-link delta reuses initial baseline instead of double-adding
    assert second_t == first_t


# --- Speed & Prefabs ------------------------------------------------------------------------

def test_speed_and_prefabs_opens_the_set_with_the_factors(app) -> None:
    class Workspace:
        loading = False
        _chart = SimpleNamespace(path="actionchart/player/run.paac")

        def __init__(self):
            self.opened, self.applied = [], []

        def open_set(self, path):
            self.opened.append(path)
            return path == "actionchart/player/run.paac"

        def apply_factors(self, factors, linked=None):
            self.applied.append((factors, linked))

    workspace = Workspace()
    window = SimpleNamespace(_tool_widgets_by_key={"speed_prefabs": workspace}, _activate_tool_key=lambda key: None)
    lines = A.apply_speed(window, record())
    factors, linked = workspace.applied[0]
    assert factors.set == 1.25 and dict(factors.moves) == {"character/action/player/run_f.paa": 1.5} and linked is False
    assert "1 clip factors" in lines[0]
    assert "no move speeds" in A.apply_speed(window, R.from_live(ITEM, {"material": {"metallic": 1}}))[0]


def test_speed_and_prefabs_is_what_the_move_speed_preview_sends() -> None:
    from cdmw.services.animation_speed_service import SpeedFactors

    move = lambda clip, kind: SimpleNamespace(clip=clip, kind=kind)
    chart = SimpleNamespace(path="actionchart/player/run.paac", moves=[move("c/run_f.paa", "run"), move("c/walk_f.paa", "walk"),
                                                                     move("c/idle.paa", "idle")])
    workspace = SimpleNamespace(_chart=chart, factors=lambda: SpeedFactors(set=1.2, kinds={"run": 1.5},
                                                                           moves={"c/walk_f.paa": 0.75}))
    spec = SP.speed_spec(workspace)
    assert spec.op == "speed_live" and spec.args == {"path": "actionchart/player/run.paac",
                                                     "factors": {"c/run_f.paa": 1.5, "c/walk_f.paa": 0.75}, "rate_factor": 1.2}
    assert "Open an action chart" in SP.speed_spec(None)
    same = SimpleNamespace(_chart=chart, factors=lambda: SpeedFactors())
    assert "nothing to preview" in SP.speed_spec(same)


# --- Mesh Editor ---------------------------------------------------------------------------

PARTS = [{"id": "p0", "name": "Blade"}, {"id": "p1", "name": "Gem"}, {"id": "p2", "name": "Grip"}, {"id": "p3", "name": "Cloth"}]


def test_mesh_editor_gets_the_shaders_cdmw_has_and_the_glow() -> None:
    commands, lines = A.mesh_commands(record(), PARTS)
    assert commands[0] == ("replacement_shader_controls", {"part_ids": ["p1"],
                                                           "shader_controls": {"shader": "SkinnedMeshGlass", "values": {}}})
    assert commands[1] == ("replacement_shader_controls", {"part_ids": ["p3"],
                                                           "shader_controls": {"shader": "SkinnedMeshTransparency", "values": {}}})
    command, arguments = commands[2]
    assert command == "replacement_emission" and arguments["part_ids"] == ["p0", "p1", "p2", "p3"]
    assert arguments["emission"]["color"] == (1.0, 0.25, 0.0) and arguments["emission"]["intensity"] == 8.0
    assert any("Ghost on part 3 has no CDMW shader" in line for line in lines)
    assert any("smoothness and metallic" in line for line in lines)
    from cdmw.domain.mesh.shader_controls import ShaderControls

    assert ShaderControls.from_dict(commands[0][1]["shader_controls"]).shader == "SkinnedMeshGlass"


def test_mesh_commands_go_one_at_a_time_while_the_editor_is_free(app) -> None:
    sent = []

    class Tab(QObject):
        standalone_rust_protocol_thread = None
        standalone_rust_protocol_queue = ()

        def _rust_host_message(self, kind, request_id=0, extra=None):
            return {"kind": kind, **(extra or {})}

        def _send_rust_message(self, message):
            sent.append(message["command"])
            self.standalone_rust_protocol_thread = object()  # Busy until the helper answers.
            return True

    tab = Tab()
    done = []
    A.MeshPromotionApplier(tab, [("a", {}), ("b", {})], done.append, interval_ms=10)
    assert sent == ["a"]
    wait_until(app, lambda: False, timeout=0.1)
    assert sent == ["a"]  # Still busy: the next one waits.
    tab.standalone_rust_protocol_thread = None
    assert wait_until(app, lambda: sent == ["a", "b"])
    tab.standalone_rust_protocol_thread = None
    assert wait_until(app, lambda: done == [[]])


def test_the_geometry_preview_rebuilds_the_working_mesh_off_the_ui_thread_into_a_mod(app, tmp_path) -> None:
    import threading

    live_link_hub().publish(S.LiveLinkSnapshot("ready", "", status=status_doc()))
    threads = []

    class Service:
        def capture_export_snapshot(self, session_id, stop_event=None):
            threads.append(threading.current_thread() is threading.main_thread())
            return SimpleNamespace(session=session_id, archive_refit_context=None, shadow=False)

        def rebuild_result_from_snapshot(self, snapshot):
            assert snapshot.shadow is True  # In source coordinates, as Finish validates.
            companions = (SimpleNamespace(path="character/modelproperty/weapon/sword_0039.pac_xml", data=b"<x/>"),)
            return SimpleNamespace(data=b"PAC!", companion_files=companions), {}

    class Session:
        closed = False
        shadow_service = Service()
        shadow_session_id = "shadow-1"

        def _source_coordinate_snapshot(self, snapshot):
            return SimpleNamespace(**{**vars(snapshot), "shadow": True})

    tab = SimpleNamespace(standalone_rust_authoring_session=Session(),
                          _current_target_entry=lambda: SimpleNamespace(path="character/model/weapon/sword_0039.pac"))
    spec = SP.mesh_geometry_spec(tab)
    assert spec.op == "import" and spec.stage == "mod" and spec.source_hash == "0123456789abcdef"
    assert threads == []  # Nothing read on the UI thread.
    files = []
    worker = threading.Thread(target=lambda: files.extend(spec.prepare(tmp_path, None)))
    worker.start()
    worker.join(5)
    assert threads == [False]
    assert files == [("character/model/weapon/sword_0039.pac", b"PAC!"),
                     ("character/modelproperty/weapon/sword_0039.pac_xml", b"<x/>")]
    other = SimpleNamespace(standalone_rust_authoring_session=Session(),
                            _current_target_entry=lambda: SimpleNamespace(path="character/model/armor/helm.pac"))
    assert "Focus the same item" in SP.mesh_geometry_spec(other)
    assert SP.mesh_original_spec().args == {"instance": "focused"}
    assert "Open a game model" in SP.mesh_geometry_spec(SimpleNamespace(_current_target_entry=lambda: None))


def test_a_kept_record_is_opened_again_and_applied_from_the_drawer(app, tmp_path) -> None:
    from PySide6.QtCore import QThreadPool

    from cdmw.services.live_link_promotion import promote_to_draft
    from cdmw.ui.live_link.controller import LiveLinkController
    from cdmw.ui.live_link.drawer import LiveLinkDrawer
    from cdmw.workers.live_link_worker import LiveLinkPoller

    kept = promote_to_draft(record(), tmp_path / "drafts").path

    class Workspace:
        loading = False
        applied = []
        _chart = SimpleNamespace(path="actionchart/player/run.paac")

        def open_set(self, path):
            return True

        def apply_factors(self, factors, linked=None):
            self.applied.append(factors)

    class Shell(QObject):
        def __init__(self):
            super().__init__()
            self.messages = []
            self._tool_widgets_by_key = {"speed_prefabs": Workspace()}
            self.archive = None

        def _activate_tool_key(self, key):
            pass

        def _mesh_saved_work_root(self):
            return tmp_path / "drafts"

        def set_status_message(self, message, *, error=False, source=""):
            self.messages.append((message, error))

    shell = Shell()
    controller = LiveLinkController(shell, poller=LiveLinkPoller(pool=QThreadPool()))
    assert "no focused item" in controller.promotion_record()
    drawer = LiveLinkDrawer(shell)
    assert "Opened the promoted live edits of Sword" in drawer.open_record(str(kept))
    assert controller.promotion_record() == record()
    message = drawer.apply_record("speed")
    assert "set factor 1.25" in message and Workspace.applied[0].moves == {"character/action/player/run_f.paa": 1.5}
    assert "could not be read" in controller.open_promoted_record(tmp_path / "missing.json")
    drawer.close()
    controller.request_shutdown()


def test_the_geometry_preview_rebuilds_a_real_exact_session_with_its_unfinished_edit(app, tmp_path) -> None:
    """A real MeshService and RustMeshAuthoringSession (the exact-output fixture): the shadow path carries
    an edit the authoritative session does not have yet; the controller path rebuilds the document."""

    from cdmw.domain.mesh import MeshEditCommand, MeshEditSelection
    from cdmw.modding.mesh_parser import parse_pac
    from tests.test_mesh_rust_authoring_exact_output import _open_exact_session

    source, service, editor = _open_exact_session(tmp_path / "session")
    target = lambda: SimpleNamespace(path="owned-rust-exact.pac")
    try:
        controller_tab = SimpleNamespace(standalone_rust_authoring_session=None, _current_target_entry=target,
                                         standalone_controller=SimpleNamespace(
                                             mesh_service=service, active_session_id=editor.authoritative_session_id))
        files = SP.mesh_geometry_spec(controller_tab).prepare(tmp_path, None)
        assert files[0][0] == "owned-rust-exact.pac" and files[0][1] == source  # No edit: the exact bytes.
        deleted = editor.shadow_service.apply_command(editor.shadow_session_id, MeshEditCommand(
            "delete", selection=MeshEditSelection.from_maps(vertices_by_submesh={0: (0,)}),
            params={"_include_preview_deltas": False}, mode="edit"))
        assert deleted.ok
        shadow_tab = SimpleNamespace(standalone_rust_authoring_session=editor, _current_target_entry=target)
        edited = SP.mesh_geometry_spec(shadow_tab).prepare(tmp_path, None)
        assert edited[0][0] == "owned-rust-exact.pac" and edited[0][1] != source
        before = len(parse_pac(source, "owned-rust-exact.pac").submeshes[0].vertices)
        after = len(parse_pac(edited[0][1], "owned-rust-exact.pac").submeshes[0].vertices)
        assert after == before - 1  # The unfinished delete is in the preview.
        # The authoritative document is untouched: the preview publishes nothing.
        assert SP.mesh_geometry_spec(controller_tab).prepare(tmp_path, None)[0][1] == source
    finally:
        editor.close() if hasattr(editor, "close") else None


def test_review_fixes_weapon_match_repeat_apply_speed_wait_template_failure_and_record_source(app) -> None:
    from tools.placement_studio.model import Socket, Vec3

    # The weapon is found by its model path even when the list shows another label.
    box = QComboBox()
    box.addItem("(none)", None)
    box.addItem("Longsword of the North", SimpleNamespace(weapon_id="sword_0039", mesh_path=ITEM["archive_path"]))
    assert A._select_weapon(box, record()) and box.currentIndex() == 1

    # Applying the same record twice does not add the offset twice.
    class Edits:
        def __init__(self):
            self.sockets = {("w.xml", "C"): Socket("C", translation=Vec3(0.1, 0, 0))}

        def socket(self, path, name):
            return self.sockets.get((path, name))

        @contextlib.contextmanager
        def undo_step(self):
            yield

        def set_rotation_quaternion(self, path, name, value):
            self.sockets[(path, name)] = Socket(name, rotation=value, translation=self.sockets[(path, name)].translation)

        def set_translation(self, path, name, value):
            self.sockets[(path, name)] = Socket(name, rotation=self.sockets[(path, name)].rotation, translation=value)

    studio = SimpleNamespace(_session=SimpleNamespace(bindings=lambda: [SimpleNamespace(
        part_name="Blade", part=SimpleNamespace(out_child_socket="C", in_child_socket=""))]))
    studio._edits, studio._weapon_box = Edits(), box
    studio._part_box = QComboBox()
    studio._part_box.addItem("Blade", "Blade")
    studio._selected_part = "Blade"
    studio._mesh_role_box, studio._carry_box = QComboBox(), QComboBox()
    studio._socket_file_of = lambda name: "w.xml"
    studio._after_edit = lambda: None
    window = SimpleNamespace(_tool_widgets_by_key={"placement_studio": SimpleNamespace(_studio=studio)},
                             _activate_tool_key=lambda key: None)
    only_offset = R.from_live(ITEM, {"placement": TWEAKS["placement"]})
    A.apply_to_placement(window, only_offset)
    first = studio._edits.sockets[("w.xml", "C")].translation
    A.apply_to_placement(window, only_offset)
    assert studio._edits.sockets[("w.xml", "C")].translation == first == Vec3(0.11, 0.02, 0.03)

    # Speed & Prefabs still reading its sets: the factors wait until the set is shown.
    class Workspace:
        loading = True
        _pending_set = ""
        _chart = None

        def __init__(self):
            self.applied = []

        def open_set(self, path):
            self._pending_set = path
            return True

        def apply_factors(self, factors, linked=None):
            self.applied.append(factors)

    workspace = Workspace()
    window = SimpleNamespace(_tool_widgets_by_key={"speed_prefabs": workspace}, _activate_tool_key=lambda key: None)
    done = []
    assert "once it is shown" in A.apply_speed(window, record(), done.append)[0]
    wait_until(app, lambda: False, timeout=0.3)
    assert workspace.applied == [] and done == []
    workspace.loading, workspace._pending_set = False, ""
    workspace._chart = SimpleNamespace(path="actionchart/player/run.paac")
    assert wait_until(app, lambda: done)
    assert workspace.applied[0].set == 1.25 and "1 clip factors" in done[0][0]

    # A template that fails to load drops the waiting apply: picking it later by hand applies nothing.
    class Controller(QObject):
        template_changed = Signal(object)
        template_failed = Signal(str)

        def __init__(self):
            super().__init__()
            self.draft, self.snapshot, self.placements = SimpleNamespace(template_key=None), object(), []

        def set_model_placement(self, placement):
            self.placements.append(placement)

        def commit_effect_workspace(self, state):
            return True

    controller = Controller()
    workflow = SimpleNamespace(controller=controller, prefill_template=lambda key: None)
    window = SimpleNamespace(_tool_widgets_by_key={"new_item_studio": workflow}, _activate_tool_key=lambda key: None)
    reports = []
    A.apply_to_new_item(window, record(), reports.append)
    controller.template_failed.emit("not in the catalogue")
    assert "could not read template 240026" in reports[-1][0]
    controller.draft.template_key = 240026
    controller.template_changed.emit(None)
    assert controller.placements == []

    # The shader panel's own parts decide which parts get a shader.
    commands, lines = A.mesh_commands(record(), PARTS, shader_part_ids={"p3"})
    assert [arguments["part_ids"] for command, arguments in commands if command == "replacement_shader_controls"] == [["p3"]]
    assert any("takes no shader controls" in line for line in lines)


def test_the_drawer_says_which_record_it_applies_and_goes_back_to_the_live_state(app, tmp_path) -> None:
    from PySide6.QtCore import QThreadPool

    from cdmw.services.live_link_promotion import promote_to_draft
    from cdmw.ui.live_link.controller import LiveLinkController
    from cdmw.ui.live_link.drawer import LiveLinkDrawer
    from cdmw.workers.live_link_worker import LiveLinkPoller

    kept = promote_to_draft(record(), tmp_path / "drafts").path

    class Shell(QObject):
        archive = None

        def _mesh_saved_work_root(self):
            return tmp_path / "drafts"

        def set_status_message(self, message, *, error=False, source=""):
            pass

    shell = Shell()
    controller = LiveLinkController(shell, poller=LiveLinkPoller(pool=QThreadPool()))
    drawer = LiveLinkDrawer(shell)
    assert not drawer.live_state_action.isEnabled()
    drawer.open_record(str(kept))
    assert "record: Sword" in drawer.promote_button.text() and drawer.live_state_action.isEnabled()
    drawer.use_live_state()
    assert controller.loaded_record is None and drawer.promote_button.text() == "Promote Live Edits"
    assert "no focused item" in controller.promotion_record()
    drawer.close()
    controller.request_shutdown()
