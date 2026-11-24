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
    assert kept_only == ("carry destinations (Placement & Animations sets them; Live Edit's Carry page in the game)",)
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
    assert any("Placement & Animations" in line for line in lines) and any("Speed & Prefabs" in line for line in lines)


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


# --- Speed & Prefabs ------------------------------------------------------------------------

def test_speed_and_prefabs_opens_the_set_with_the_factors(app) -> None:
    class Workspace:
        loading = False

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
