from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PySide6.QtCore import QEventLoop, QThread, QTimer
from PySide6.QtWidgets import QApplication, QDialog, QWidget

from cdmw.ui.mesh_editor.archive_refit_flow import prepare_archive_refit_event
from cdmw.ui.mesh_editor.replace_from_archive_dialog import ReplaceFromArchivePickerDialog
from cdmw.ui.mesh_editor.tab_rust_process import MeshEditorRustProcessMixin
from cdmw.ui.shell.tab_registry import DetachedToolWindow
from cdmw.workers.mesh_editor_aux_workers import MeshArchiveSessionLoadWorker
from tests.test_mesh_rust_authoring_exact_output import _open_exact_session, _request
from tests.test_mesh_rust_editor_selection import _tab, _dispose
from tests.test_replace_from_archive_dialog import _Catalogue, _entry, _context, _session


@pytest.fixture(autouse=True)
def _game_archive_body_source(monkeypatch):
    """Load body first asks for its source; these tests choose the game archives."""
    from cdmw.ui.mesh_editor.refit_body_source_dialog import RefitBodyChoice

    monkeypatch.setattr("cdmw.ui.mesh_editor.refit_body_source_dialog.choose_refit_body_source",
                        lambda *args, **kwargs: RefitBodyChoice("archive"))


@pytest.mark.parametrize("role", ["body", "armor"])
@pytest.mark.parametrize("detached", [False, True])
def test_archive_refit_picker_uses_the_shell_archive_workspace(role, detached):
    app = QApplication.instance() or QApplication([])
    owner = QWidget()
    catalogue = _Catalogue()
    catalogue.current_session = _session()
    target, selected = _entry("body.pac", 1), _entry(f"chosen-{role}.pac", 2)
    owner.archive = SimpleNamespace(
        archive_catalogue_service=catalogue,
        archive_entries=(target,),
        archive_entries_by_normalized_path={target.path: (target,)},
        archive_entries_by_basename={target.basename: (target,)},
    )
    tool_window = (
        DetachedToolWindow(owner, "mesh_editor", "Mesh Editor") if detached else owner
    )
    tab = QWidget(tool_window)
    session = object()
    tab.standalone_rust_authoring_session = session
    tab.standalone_rust_closing = False
    tab._current_target_entry = lambda: target
    opened = []

    def choose(picker):
        opened.append(picker)
        assert picker._service is catalogue
        assert picker._session is catalogue.current_session
        assert picker.parent() is owner
        assert picker._refit_role == role
        picker.selected_entry = selected
        picker.selected_dependencies = _context(selected)
        picker.done(QDialog.Accepted)
        return QDialog.Accepted

    try:
        with patch.object(ReplaceFromArchivePickerDialog, "exec", choose):
            result = prepare_archive_refit_event(
                tab, session,
                {"command": "refit_choose_archive", "arguments": {"role": role}},
            )
        assert len(opened) == 1
        assert result["arguments"]["_archive_entry"] is selected
        assert result["arguments"]["_primary_entry"] is target
    finally:
        owner.deleteLater()
        app.processEvents()


def _wait_for_protocol_worker(tab):
    loop = QEventLoop()
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)
    thread = tab.standalone_rust_protocol_thread
    if thread is not None:
        thread.finished.connect(loop.quit)
        timer.start(5_000)
        loop.exec()
        timer.stop()
    QApplication.instance().processEvents()
    assert tab.standalone_rust_protocol_thread is None


@pytest.mark.parametrize("matching", [True, False], ids=["continued-context", "stale-context"])
def test_refit_picker_uses_continued_session_dependencies_without_browser_registration(monkeypatch, matching):
    from cdmw.ui.mesh_editor.archive_refit_flow import ArchiveRefitPickerController
    from dataclasses import replace

    app = QApplication.instance() or QApplication([])
    owner = QWidget()
    catalogue = _Catalogue()
    catalogue.current_session = _session()
    target, selected = _entry("edited.pac", 1), _entry("chosen-body.pac", 2)
    dependencies = _context(target)
    owner.mesh_editor_tab = SimpleNamespace(archive_session_dependencies=(dependencies if matching
        else _context(replace(target, prepared_sha256="other-mesh-version"))))
    owner.archive = SimpleNamespace(archive_catalogue_service=catalogue)
    opened = []
    def choose(picker):
        opened.append(picker)
        assert picker._target_dependencies is dependencies
        picker.selected_entry = selected
        picker.selected_dependencies = _context(selected)
        return QDialog.Accepted
    lookups = []
    def browser_lookup(*args):
        if matching:
            pytest.fail("The current edited session already owns its source dependency context")
        lookups.append(args)
        return dependencies
    monkeypatch.setattr("cdmw.ui.mesh_editor.archive_refit_flow.archive_workflow_dependency_context", browser_lookup)
    from cdmw.ui.mesh_editor.refit_body_source_dialog import RefitBodyChoice

    sources = []
    # The other body sources sit in the picker's dropdown; this stub would answer one.
    monkeypatch.setattr("cdmw.ui.mesh_editor.refit_body_source_dialog.choose_refit_body_source",
                        lambda *args, **kwargs: sources.append(kwargs) or RefitBodyChoice("archive"))
    try:
        with patch.object(ReplaceFromArchivePickerDialog, "exec", choose):
            chosen, _chosen_dependencies = ArchiveRefitPickerController(owner).choose(target, "body")
        # The archive body path opens the picker directly: no source step first.
        assert chosen is selected and len(opened) == 1 and sources == []
        assert bool(lookups) is not matching
    finally:
        owner.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("role", ["body", "armor"])
@pytest.mark.parametrize("reason", [
    "Archive selection cancelled; loaded meshes are unchanged",
    "Load the game archive catalogue before choosing a Refit mesh",
])
def test_archive_refit_picker_rejection_recovers_and_accepts_the_next_command(
    tmp_path, role, reason,
):
    app = QApplication.instance() or QApplication([])
    _source, authority, session = _open_exact_session(tmp_path / "session")
    tab = _tab(tmp_path)
    tab.standalone_rust_authoring_session = session
    tab.standalone_rust_process_generation = session.process_generation
    tab.standalone_rust_ready = True
    responses = []
    recovery_threads = []
    tab._send_rust_message = responses.append
    original_state_payload = session.state_payload

    def state_payload(current_session, **kwargs):
        assert current_session is session
        recovery_threads.append(QThread.currentThread() is app.thread())
        return original_state_payload(**kwargs)

    before = session.shadow_service.session_view(session.shadow_session_id)
    event = {
        **_request(session, "command_request", 1),
        "command": "refit_choose_archive", "arguments": {"role": role},
    }
    try:
        with (
            patch(
                "cdmw.ui.mesh_editor.archive_refit_flow.prepare_archive_refit_event",
                side_effect=ValueError(reason),
            ),
            patch.object(type(session), "state_payload", state_payload),
        ):
            tab._handle_rust_protocol_event(event)
            _wait_for_protocol_worker(tab)
        assert len(responses) == 1
        rejection = responses[0]
        assert rejection["event"] == "command_result"
        assert rejection["ok"] is False
        assert rejection["error"] == reason
        assert rejection["request_id"] == 1
        state = rejection["payload"]["state"]
        assert state["session_id"] == session.session_id
        assert state["base_revision"] == rejection["base_revision"] == before.revision
        assert (session.root / state["document"]["path"]).is_file()
        assert recovery_threads == [False]
        assert not session.closed
        assert not tab.standalone_rust_closing
        assert session.shadow_service.session_view(session.shadow_session_id) == before

        tab._handle_rust_protocol_event({
            **_request(session, "command_request", 2), "command": "state", "arguments": {},
        })
        _wait_for_protocol_worker(tab)
        assert len(responses) == 2
        assert responses[1]["request_id"] == 2
        assert responses[1]["ok"] is True
    finally:
        thread = tab.standalone_rust_protocol_thread
        if thread is not None:
            tab.standalone_rust_protocol_worker.stop()
            thread.quit()
            thread.wait(5_000)
            app.processEvents()
        tab.standalone_rust_authoring_session = None
        session.cancel()
        authority.close_edit_session("authoritative-rust-exact", force_without_saving=True)
        _dispose(tab)


@pytest.mark.parametrize("change", ["close", "session"])
def test_archive_refit_picker_does_not_recover_into_a_closed_or_replaced_session(tmp_path, change):
    app = QApplication.instance() or QApplication([])
    tab = _tab(tmp_path)
    session = object()
    tab.standalone_rust_authoring_session = session
    tab.standalone_rust_protocol_queue = [{
        "event": "command_request", "command": "refit_choose_archive",
        "request_id": 1, "arguments": {"role": "armor"},
    }]
    responses = []
    tab._send_rust_message = responses.append

    def close_during_picker(*_args):
        if change == "close":
            tab.standalone_rust_closing = True
        else:
            tab.standalone_rust_authoring_session = object()
        raise ValueError("The edit session closed while the archive picker was open")

    try:
        with patch(
            "cdmw.ui.mesh_editor.archive_refit_flow.prepare_archive_refit_event",
            side_effect=close_during_picker,
        ), patch("cdmw.workers.mesh_rust_editor_workers.MeshRustProtocolWorker") as worker:
            tab._start_next_rust_protocol_worker()
            app.processEvents()
        worker.assert_not_called()
        assert responses == []
        assert not tab._archive_refit_picker_active
        assert tab.standalone_rust_protocol_thread is None
    finally:
        tab.standalone_rust_authoring_session = None
        _dispose(tab)


def test_archive_refit_picker_uses_only_host_prepared_archive_objects():
    target, armor = _entry("body.pac", 1), _entry("armor.pac", 2)
    session = object()
    dependencies = _context(armor)
    calls = []

    def choose(entry, role):
        calls.append((entry, role))
        return armor, dependencies

    tab = SimpleNamespace(
        _archive_refit_picker=SimpleNamespace(choose=choose),
        _current_target_entry=lambda: target,
        standalone_rust_authoring_session=session, standalone_rust_closing=False,
    )
    event = {"command": "refit_choose_archive", "arguments": {
        "role": "armor", "path": "untrusted.obj", "_archive_entry": "untrusted",
    }}
    prepared = prepare_archive_refit_event(tab, session, event)
    assert calls == [(target, "armor")]
    assert prepared["arguments"]["_archive_entry"] is armor
    assert prepared["arguments"]["_archive_dependencies"] is dependencies
    assert "path" not in prepared["arguments"]


@pytest.mark.parametrize("change", ["session", "target", "close"])
def test_archive_refit_picker_rejects_stale_session_target_and_close(change):
    target, armor = _entry("body.pac", 1), _entry("armor.pac", 2)
    session = object()
    tab = SimpleNamespace(standalone_rust_authoring_session=session, standalone_rust_closing=False,
                          _current_target_entry=lambda: target)

    def choose(_entry, _role):
        if change == "session":
            tab.standalone_rust_authoring_session = object()
        elif change == "target":
            tab._current_target_entry = lambda: armor
        else:
            tab.standalone_rust_closing = True
        return armor, _context(armor)

    tab._archive_refit_picker = SimpleNamespace(choose=choose)
    with pytest.raises(ValueError, match="closed|changed"):
        prepare_archive_refit_event(tab, session, {"arguments": {"role": "armor"}})


def test_archive_picker_keeps_protocol_queue_single_flight():
    tab = SimpleNamespace(_archive_refit_picker_active=True)
    # No protocol worker or queue fields are touched while the modal picker runs.
    MeshEditorRustProcessMixin._start_next_rust_protocol_worker(tab)


def test_cancel_after_archive_session_open_disposes_unpublished_native_session():
    app = QApplication.instance() or QApplication([])
    worker = MeshArchiveSessionLoadWorker(3, _entry("body.pac", 1))
    closed, loaded, finished = [], [], []

    class Service:
        def load_mesh_bytes(self, *_args, **_kwargs):
            return SimpleNamespace()

        def open_edit_session(self, *_args, **_kwargs):
            worker.stop()
            return SimpleNamespace(session_id="cancelled-refit-load")

        def close_edit_session(self, session_id, *, force_without_saving):
            closed.append((session_id, force_without_saving))

    worker.loaded.connect(lambda *_args: loaded.append(True))
    worker.finished.connect(lambda: finished.append(True))
    with patch("cdmw.workers.mesh_editor_aux_workers.MeshService", Service), patch(
        "cdmw.workers.mesh_editor_aux_workers.read_archive_entry_data", return_value=(b"owned", False, ""),
    ):
        worker.run()
    assert not loaded
    assert closed == [("cancelled-refit-load", True)]
    assert finished == [True]
    app.processEvents()


def _picker_owner():
    owner = QWidget()
    catalogue = _Catalogue()
    catalogue.current_session = _session()
    target = _entry("body.pac", 1)
    owner.archive = SimpleNamespace(
        archive_catalogue_service=catalogue, archive_entries=(target,),
        archive_entries_by_normalized_path={target.path: (target,)},
        archive_entries_by_basename={target.basename: (target,)})
    return owner, catalogue, target


@pytest.mark.parametrize("source", ["dmm", "local"])
def test_the_body_pickers_dropdown_opens_the_chosen_other_source(monkeypatch, source):
    from cdmw.ui.mesh_editor.archive_refit_flow import ArchiveRefitPickerController
    from cdmw.ui.mesh_editor.refit_body_source_dialog import RefitBodyChoice

    app = QApplication.instance() or QApplication([])
    owner, _catalogue, target = _picker_owner()
    asked = []
    staged = SimpleNamespace(entry=_entry("dmm-body.pac", 9), companions=())
    monkeypatch.setattr("cdmw.ui.mesh_editor.refit_body_source_dialog.choose_refit_body_source",
                        lambda *a, **k: asked.append(k) or RefitBodyChoice("staged", staged))
    monkeypatch.setattr("cdmw.ui.mesh_editor.archive_refit_flow.merged_body_dependencies",
                        lambda dependencies, chosen: ("merged", chosen.entry))
    shown = []

    def choose(picker):
        shown.append(picker.other_body_button.isVisibleTo(picker))
        names = {action.objectName(): action for action in picker.other_body_button.menu().actions()}
        names[f"refit_body_source_menu_{source}"].trigger()
        return picker.result()

    try:
        with patch.object(ReplaceFromArchivePickerDialog, "exec", choose):
            entry, merged = ArchiveRefitPickerController(owner).choose(target, "body")
        assert shown == [True] and entry is staged.entry and merged == ("merged", staged.entry)
        assert asked[0]["initial_source"] == source and asked[0]["allow_archive"] is False
        assert asked[0]["browse_now"] is (source == "local")
    finally:
        owner.deleteLater()
        app.processEvents()


def test_only_the_body_picker_has_the_dropdown(monkeypatch):
    from cdmw.ui.mesh_editor.archive_refit_flow import ArchiveRefitPickerController

    app = QApplication.instance() or QApplication([])
    owner, _catalogue, target = _picker_owner()
    seen = []

    def choose(picker):
        seen.append(hasattr(picker, "other_body_button"))
        return QDialog.Rejected

    try:
        with patch.object(ReplaceFromArchivePickerDialog, "exec", choose):
            with pytest.raises(ValueError, match="Archive selection cancelled"):
                ArchiveRefitPickerController(owner).choose(target, "armor")
            with pytest.raises(ValueError, match="Archive selection cancelled"):
                ArchiveRefitPickerController(owner).choose(target, "body")  # Cancel is still Cancel
        assert seen == [False, True]
    finally:
        owner.deleteLater()
        app.processEvents()


def test_without_the_catalogue_load_body_offers_the_other_sources(monkeypatch):
    from cdmw.ui.mesh_editor.archive_refit_flow import ArchiveRefitPickerController
    from cdmw.ui.mesh_editor.refit_body_source_dialog import RefitBodyChoice

    app = QApplication.instance() or QApplication([])
    owner, catalogue, target = _picker_owner()
    catalogue.current_session = None
    asked = []
    monkeypatch.setattr("cdmw.ui.mesh_editor.refit_body_source_dialog.choose_refit_body_source",
                        lambda *a, **k: asked.append(k) or RefitBodyChoice("archive"))
    try:
        with pytest.raises(ValueError, match="Body selection cancelled"):
            ArchiveRefitPickerController(owner).choose(target, "body")
        assert asked[0]["allow_archive"] is False
        with pytest.raises(ValueError, match="Load the game archive catalogue"):
            ArchiveRefitPickerController(owner).choose(target, "armor")
    finally:
        owner.deleteLater()
        app.processEvents()
