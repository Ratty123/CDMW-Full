"""UI-thread glue for the Rust Morph & Refit page: Cross-Body Port, the batch queue and its pushes."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, Signal

from cdmw.domain.mesh.refit_batch import RefitBatchItemResult
from cdmw.services.mesh_refit_batch import RefitBatchOutfit, RefitBatchReport
from cdmw.services.mesh_rust_contract import RUST_HOST_REFIT_BATCH_CAPABILITY
from cdmw.ui.mesh_editor import refit_extensions_flow as flow
from tests.test_mesh_rust_refit_extensions import OUTFIT_PATH, PORT, _authoring, _entry

FOOT = "character/model/1_pc/1_phm/armor/phm_00_foot_0001.pac"


@pytest.fixture
def app():
    # A QApplication, not a bare QCoreApplication: a later test in the same run builds widgets on it.
    from PySide6.QtWidgets import QApplication

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


class FakeQueue(QObject):
    item_started = Signal(int, str)
    item_progress = Signal(int, str)
    item_finished = Signal(int, object)
    completed = Signal(object)
    failed = Signal(str)
    busy_changed = Signal(bool)

    def __init__(self):
        super().__init__()
        self.busy = False
        self.results = {}
        self.last_report = None
        self.started = []
        self.cancelled = 0
        self._id = 0

    def next_request_id(self):
        self._id += 1
        return self._id

    def start(self, request):
        self.started.append(request)
        self.busy = True
        return request.request_id

    def cancel(self):
        self.cancelled += 1


class StubTab(QObject):
    def __init__(self, session, tmp_path, *, capable=True):
        super().__init__()
        self.standalone_rust_authoring_session = session
        self.standalone_rust_capabilities = (RUST_HOST_REFIT_BATCH_CAPABILITY,) if capable else ()
        self.sent = []
        self.revealed = []
        self.settings = SimpleNamespace(fileName=lambda: str(tmp_path / "settings.ini"))
        self._owner_window = SimpleNamespace(archive=SimpleNamespace(
            _reveal_archive_path_in_live_catalogue=lambda path: self.revealed.append(path) or True))

    def window(self):
        return self._owner_window

    def tr(self, text):
        return text

    def _rust_host_message(self, event, *, request_id, extra):
        return {"event": event, "request_id": request_id, **extra}

    def _send_rust_message(self, message):
        self.sent.append(message)
        return True


@pytest.fixture
def queue(monkeypatch):
    fake = FakeQueue()
    monkeypatch.setattr(flow, "_queue", lambda: fake)
    return fake


def _event(command, **arguments):
    return {"event": "command_request", "command": command, "arguments": arguments}


def test_cross_body_port_opens_the_port_window_for_the_loaded_pair(app, tmp_path, monkeypatch):
    import cdmw.ui.mesh_editor.archive_refit_flow as refit_flow
    from cdmw.domain.mesh.cross_body import CrossBodySettings

    session, _garment = _authoring()
    tab = StubTab(session, tmp_path)
    asked = []

    def choose(owner, outfit, body, dependencies):
        asked.append((outfit.path, body.path))
        return CrossBodySettings.from_dict(PORT)

    monkeypatch.setattr(refit_flow, "choose_cross_body_port", choose)
    prepared = flow.prepare_refit_extension_event(tab, session, _event("refit_port_outfit", action="choose"))
    assert asked == [(OUTFIT_PATH, "character/model/1_pc/2_phw/nude/phw_00_nude_0001.pac")]
    assert prepared["arguments"] == {"action": "choose", "_cross_body": PORT}
    monkeypatch.setattr(refit_flow, "choose_cross_body_port", lambda *args: None)
    assert flow.prepare_refit_extension_event(
        tab, session, _event("refit_port_outfit", action="choose"))["arguments"] == {"action": "clear"}

    def cancel(*_args):
        raise ValueError("Body selection cancelled; loaded meshes are unchanged")

    monkeypatch.setattr(refit_flow, "choose_cross_body_port", cancel)
    assert flow.prepare_refit_extension_event(
        tab, session, _event("refit_port_outfit", action="choose"))["arguments"]["_cancelled"] is True
    # Worker-only actions pass through untouched.
    event = _event("refit_port_outfit", action="strict", strict=False)
    assert flow.prepare_refit_extension_event(tab, session, event) is event


def test_a_same_rig_outfit_needs_no_port(app, tmp_path, monkeypatch):
    import cdmw.services.mesh_refit_cross_body as cross

    session, _garment = _authoring()
    monkeypatch.setattr(cross, "detect_cross_body", lambda outfit, body: None)
    with pytest.raises(ValueError, match="same rig"):
        flow.prepare_refit_extension_event(StubTab(session, tmp_path), session,
                                           _event("refit_port_outfit", action="choose"))


def test_start_builds_the_request_from_the_session_and_pushes_progress(app, tmp_path, queue):
    session, _garment = _authoring()
    from cdmw.domain.mesh.jiggle_transfer import JIGGLE_TRANSFER_KEY

    context = session.shadow_service.session.archive_refit_context
    session.shadow_service.session.archive_refit_context = context.with_refit_extension(
        JIGGLE_TRANSFER_KEY, {"version": 1, "strength": 0.5, "max_distance": 0.03, "region": "all",
                              "selected_parts": [], "exclude_rigid": True, "blend_bone_weights": True})
    tab = StubTab(session, tmp_path)
    with pytest.raises(ValueError, match="Add outfits"):
        flow.prepare_refit_extension_event(tab, session, _event("refit_batch", action="start"))
    session.refit_batch_outfits = [RefitBatchOutfit(_entry(FOOT), b"foot", None)]
    prepared = flow.prepare_refit_extension_event(
        tab, session, _event("refit_batch", action="start", reference_body=False, body_weights=True))
    assert prepared["arguments"] == {"action": "start", "_prepared": True}
    (request,) = queue.started
    assert request.request_id == 1 and request.body_entry.path.endswith("phw_00_nude_0001.pac")
    assert [o.entry.path for o in request.outfits] == [FOOT]
    assert request.recipe.reference_body is False and request.recipe.jiggle.strength == 0.5
    assert request.bundle_root is None
    assert request.work_root.parent.name == "mesh_refit_batch"
    assert tab.sent[-1]["event"] == "refit_batch" and tab.sent[-1]["state"]["busy"] is True
    queue.item_started.emit(0, FOOT)
    assert tab.sent[-1]["state"]["progress"] == {"0": "Fitting phm_00_foot_0001.pac..."}
    result = RefitBatchItemResult(FOOT, status="needs_manual_touch_up", reason="Behind the skin.")
    queue.results[0] = result
    queue.item_finished.emit(0, result)
    queue.busy = False
    report = RefitBatchReport(1, [result])
    queue.last_report = report
    queue.completed.emit(report)
    state = tab.sent[-1]["state"]
    assert state["progress"] == {} and state["finished"][0]["label"] == "Needs manual touch-up"
    assert state["report"]["flagged"] == [FOOT]
    assert state["message"].startswith("Batch finished: 0 Pass")
    flow.prepare_refit_extension_event(tab, session, _event("refit_batch", action="show_flagged", outfit=FOOT))
    assert tab.revealed == [FOOT]
    with pytest.raises(ValueError, match="not flagged"):
        flow.prepare_refit_extension_event(tab, session, _event("refit_batch", action="show_flagged",
                                                                outfit=OUTFIT_PATH))
    flow.prepare_refit_extension_event(tab, session, _event("refit_batch", action="cancel"))
    assert queue.cancelled == 1


def test_a_bundle_asks_for_its_folder_and_a_cancelled_choice_starts_nothing(app, tmp_path, queue, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    session, _garment = _authoring()
    session.refit_batch_outfits = [RefitBatchOutfit(_entry(FOOT), b"foot", None)]
    tab = StubTab(session, tmp_path)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *args: ""))
    with pytest.raises(ValueError, match="no folder"):
        flow.prepare_refit_extension_event(tab, session, _event("refit_batch", action="start", bundle=True))
    assert queue.started == []
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *args: str(tmp_path / "out")))
    flow.prepare_refit_extension_event(tab, session, _event("refit_batch", action="start", bundle=True,
                                                            bundle_name="Damiane armour"))
    assert queue.started[0].bundle_root == tmp_path / "out" / "Damiane armour"


def test_add_outfit_hands_the_picked_entry_to_the_worker(app, tmp_path, queue, monkeypatch):
    import cdmw.ui.mesh_editor.archive_refit_flow as refit_flow

    session, _garment = _authoring()
    picked = _entry(FOOT)

    class Picker:
        def __init__(self, owner):
            self.owner = owner

        def choose(self, target, role):
            assert role == "armor"
            return picked, "deps"

    monkeypatch.setattr(refit_flow, "ArchiveRefitPickerController", Picker)
    tab = StubTab(session, tmp_path)
    tab._current_target_entry = lambda: _entry(OUTFIT_PATH)
    prepared = flow.prepare_refit_extension_event(tab, session, _event("refit_batch", action="add_outfit"))
    assert prepared["arguments"] == {"action": "add_outfit", "_prepared": True,
                                     "_outfit_entry": picked, "_outfit_dependencies": "deps"}
    # List edits stay on the worker; nothing is prepared for them.
    event = _event("refit_batch", action="remove", index=0)
    assert flow.prepare_refit_extension_event(tab, session, event) is event


def test_a_helper_without_the_capability_gets_no_batch_events(app, tmp_path, queue):
    session, _garment = _authoring()
    tab = StubTab(session, tmp_path, capable=False)
    flow.prepare_refit_extension_event(tab, session, _event("refit_batch", action="cancel"))
    queue.busy_changed.emit(True)
    assert tab.sent == []
    flow.after_command(tab, {"command": "refit_batch"})
    assert tab.sent == []


def test_a_reopened_editor_sees_a_running_batch_but_no_queue_is_made_for_it(app, tmp_path, monkeypatch):
    from cdmw.workers.mesh_refit_batch_worker import _SHARED_ATTRIBUTE

    session, _garment = _authoring()
    tab = StubTab(session, tmp_path)
    monkeypatch.delattr(app, _SHARED_ATTRIBUTE, raising=False)
    monkeypatch.setattr(flow, "_queue", lambda: pytest.fail("no queue may be created on open"))
    assert flow.push_on_ready(tab) is False and tab.sent == []
    running = FakeQueue()
    running.busy = True
    running._closed = False
    monkeypatch.setattr(app, _SHARED_ATTRIBUTE, running, raising=False)
    monkeypatch.setattr(flow, "_queue", lambda: running)
    assert flow.push_on_ready(tab) is True
    assert tab.sent[-1]["event"] == "refit_batch" and tab.sent[-1]["state"]["busy"] is True
