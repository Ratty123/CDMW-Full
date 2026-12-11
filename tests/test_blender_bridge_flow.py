"""T1: the Mesh Editor tab glue for the Blender Bridge, with a stub tab.

Covers what the Rust tab's three hooks call: command preparation on the UI
thread, state pushes gated on the helper's capability, poll start and stop,
the replacement handoff, and shutdown telling Blender the link is closing.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QCoreApplication, QObject, Signal

from cdmw.services.blender_bridge.controller import BlenderBridgeController
from cdmw.services.mesh_rust_contract import RUST_HOST_BLENDER_BRIDGE_CAPABILITY
from cdmw.ui.mesh_editor import blender_bridge_flow as flow
from tests.blender_bridge_helpers import FakeBlender


class StubTab(QObject):
    status_message_requested = Signal(str, bool)

    def __init__(self, session, *, capable=True):
        super().__init__()
        self.standalone_rust_authoring_session = session
        self.standalone_rust_capabilities = (RUST_HOST_BLENDER_BRIDGE_CAPABILITY,) if capable else ()
        self.standalone_rust_closing = False
        self.sent = []

    def _rust_host_message(self, event, *, request_id, extra):
        return {"event": event, "request_id": request_id, **extra}

    def _send_rust_message(self, message):
        self.sent.append(message)
        return True


@pytest.fixture
def app():
    # A QApplication, not a bare QCoreApplication: a later test in the same run builds widgets on it.
    import os

    from PySide6.QtWidgets import QApplication

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def _pump(app, until, seconds=5.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and not until():
        app.processEvents()
        time.sleep(0.01)
    return until()


def test_preparation_adds_blender_and_workspace_and_hands_off_a_replacement(tmp_path, monkeypatch, app):
    import cdmw.ui.new_item.blender_setting as blender_setting
    from cdmw.ui.mesh_editor import replacement_flow

    monkeypatch.setattr(blender_setting, "blender_for_fbx", lambda: "C:/Blender/blender.exe")
    controller = BlenderBridgeController(tmp_path / "ws")
    tab = StubTab(SimpleNamespace(blender_bridge=controller))
    tab.blender_bridge_workspace = tmp_path / "ws"
    event = flow.prepare_blender_bridge_event(tab, tab.standalone_rust_authoring_session,
                                              {"command": "blender_bridge_edit", "arguments": {}})
    # No archives are loaded for a stub tab, so poses come out procedural.
    assert event["arguments"] == {"_blender": "C:/Blender/blender.exe", "_workspace": str(tmp_path / "ws"),
                                  "_archive_source": None}

    staged = SimpleNamespace(token="tok", route="replacement", seq=3,
                             assets=(SimpleNamespace(glb=tmp_path / "asset0.glb"),))
    controller.staged, controller.review = staged, {"parts": [], "mesh_revision": 5}
    controller.link = SimpleNamespace(package={"parts": [{"has_cloth_binding": True}]}, return_waiting={"seq": 3})
    tab.standalone_rust_authoring_session.shadow_session_id = "current"
    tab.standalone_rust_authoring_session.shadow_service = SimpleNamespace(
        session_view=lambda sid: SimpleNamespace(revision=5), _session=lambda sid: SimpleNamespace(),
    )
    monkeypatch.setattr(replacement_flow, "source_path_override", None)
    event = flow.prepare_blender_bridge_event(tab, tab.standalone_rust_authoring_session,
                                              {"command": "replacement_choose",
                                               "arguments": {"scope": "entire", "blender_bridge_token": "tok"}})
    assert event["arguments"] == {"scope": "entire", "_bridge_seq": 3}
    assert replacement_flow.source_path_override is None
    assert controller.handoff_path == str(tmp_path / "asset0.glb")
    assert controller.handoff_seq == 3 and not controller.pending_cloth_drop
    with pytest.raises(Exception, match="out of date"):
        flow.prepare_blender_bridge_event(tab, tab.standalone_rust_authoring_session,
                                          {"command": "replacement_choose",
                                           "arguments": {"blender_bridge_token": "tok"}})
    controller.replacement_choice_failed(3)
    assert controller.handoff_seq is None and not controller.handoff_path
    assert controller.link.return_waiting == {"seq": 3}


def test_state_is_pushed_after_every_bridge_command_only_to_a_capable_helper(tmp_path, app):
    controller = BlenderBridgeController(tmp_path / "ws")
    tab = StubTab(SimpleNamespace(blender_bridge=controller))
    controller.set_fast_apply(True)
    # No link exists yet: the toggle must still reach the panel.
    flow.after_command(tab, {"command": "blender_bridge_fast_apply"}, {})
    assert tab.sent[-1]["event"] == "blender_bridge" and tab.sent[-1]["state"]["fast_apply"] is True
    flow.after_command(tab, {"command": "select"}, {})
    assert len(tab.sent) == 1
    old_helper = StubTab(SimpleNamespace(blender_bridge=controller), capable=False)
    flow.after_command(old_helper, {"command": "blender_bridge_fast_apply"}, {})
    assert old_helper.sent == []


def test_polling_starts_with_a_link_delivers_state_and_shutdown_closes_the_link(tmp_path, app):
    from cdmw.services.blender_bridge.link import CdmwLink

    controller = BlenderBridgeController(tmp_path / "ws")
    controller.link = CdmwLink(tmp_path / "ws", "Body", alive=lambda pid: True)
    controller.link.begin_export()
    controller.link.mark_attach()
    session = SimpleNamespace(blender_bridge=controller, shadow_service=None, shadow_session_id="")
    tab = StubTab(session)
    flow.after_command(tab, {"command": "blender_bridge_edit"}, {})
    worker = flow._state(tab).worker
    assert worker is not None
    peer = FakeBlender(controller.link.root, controller.link.link_id)
    peer.hello()
    assert _pump(app, lambda: any(m.get("state", {}).get("link") == "connected" for m in tab.sent))
    thread = flow._state(tab).thread
    flow.shutdown(tab)
    assert worker.is_stopping()
    assert _pump(app, thread.isFinished)
    assert [m["type"] for m in peer.receive()][-1] == "link_closing"
    # A late result from the stopped worker is dropped.
    before = len(tab.sent)
    flow._deliver(tab, worker.generation, {"state": {"link": "connected"}, "events": []})
    assert len(tab.sent) == before
    # As the application's event loop would: let the reaper release the worker and run deferred deletes.
    from PySide6.QtCore import QEvent

    from cdmw.workers import thread_lifetime

    assert _pump(app, lambda: thread_lifetime._reaper is None or thread_lifetime._reaper.held_count() == 0)
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def test_a_finished_replacement_apply_tells_blender(tmp_path, app):
    controller = BlenderBridgeController(tmp_path / "ws")
    results = []
    controller.handoff_seq = 9
    controller.link = SimpleNamespace(send_result=lambda outcome, **kw: results.append((outcome, kw["seq"])),
                                      package={})
    controller.state = lambda **kw: {"link": "connected"}
    controller.poll = lambda: []
    controller.close = lambda: None
    tab = StubTab(SimpleNamespace(blender_bridge=controller))
    flow.after_command(tab, {"command": "replacement_apply"}, {})
    assert results == [("applied", 9)] and controller.handoff_seq is None
    flow.after_command(tab, {"command": "replacement_apply"}, {})
    assert results == [("applied", 9)]
    # Replacement choose while handoff_seq is set pushes cleared review/return_waiting state.
    controller.handoff_seq = 10
    tab.sent.clear()
    flow.after_command(tab, {"command": "replacement_choose"}, {})
    assert len(tab.sent) == 1 and tab.sent[0]["event"] == "blender_bridge"
    thread = flow._state(tab).thread
    flow.shutdown(tab)
    assert thread is None or _pump(app, thread.isFinished)


def test_settings_setup_and_window_menu_expose_blender_bridge(tmp_path, app, monkeypatch):
    from PySide6.QtCore import QSettings
    from cdmw.ui.settings_tab import SettingsTab
    from cdmw.ui.shell.menus import ShellMenusMixin
    from PySide6.QtWidgets import QMainWindow

    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr("cdmw.ui.new_item.blender_setting.blender_for_fbx", lambda: "")
    tab = SettingsTab(settings=settings, theme_key="default")
    try:
        assert tab.choose_blender_button.text() == "Choose Blender..."
        assert tab.install_blender_bridge_button.text() == "Install / Update Bridge in Blender"
        assert "Not set" in tab.blender_executable_path_label.text()
        assert "Bundled add-on ready" in tab.blender_bridge_status_label.text()
    finally:
        tab.close()

    class _DummyShell(ShellMenusMixin, QMainWindow):
        def __init__(self):
            super().__init__()
            self.archive = SimpleNamespace()
            self._build_support_heart_icon = lambda: self.windowIcon()

    shell = _DummyShell()
    shell._build_shell_menus()
    assert shell.live_link_chip is None
    assert shell.blender_bridge_action.text() == "Blender Bridge (Experimental)..."
    shell.close()


def test_always_on_hub_auto_opens_new_item_and_delivers_mesh_handoff(tmp_path, app, monkeypatch):
    from cdmw.blender_addon.cdmw_blender_bridge.core import registry
    from cdmw.services.blender_bridge.bodies import ArchiveBodies
    from cdmw.services.blender_bridge.catalog import ArchiveMeshCatalog
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub
    from tests.blender_bridge_helpers import FakeBlender

    class LazyNewItemTab:
        def __init__(self):
            self.widget = None
            self.callbacks = []
            self.started = []

        def widget_if_created(self):
            return self.widget

        def when_created(self, cb):
            if self.widget is not None:
                cb(self.widget)
            else:
                self.callbacks.append(cb)

        def materialize(self):
            skin = SimpleNamespace(findData=lambda val: 0, setCurrentIndex=lambda idx: None, currentData=lambda: "preserve")
            checked = []
            model_panel = SimpleNamespace(
                import_skin_policy=skin,
                import_model=SimpleNamespace(setChecked=lambda v: checked.append(v)),
                _start_import=lambda p, pol: self.started.append((str(p), pol)),
            )
            self.widget = SimpleNamespace(
                _panels_built=True,
                controller=SimpleNamespace(busy=False),
                model_panel=model_panel,
            )
            for cb in list(self.callbacks):
                cb(self.widget)
            self.callbacks.clear()

    lazy = LazyNewItemTab()
    activated = []
    window = SimpleNamespace(
        blender_bridge_workspace=tmp_path / "ws",
        new_item_studio_tab=lazy,
        _activate_tool_key=lambda key: (activated.append(key), lazy.materialize() if key == "new_item_studio" else None),
        set_status_message=lambda *a, **kw: None,
    )
    flow.stop_hub()
    hub = flow.ensure_hub_for_window(window)
    try:
        assert hub is not None
        assert any(r["kind"] == "hub" for r in registry.read_registry(hub.link.bridge_root))
        model = tmp_path / "custom.glb"
        model.write_bytes(b"glb")
        done = []
        err = flow.send_to_create_new_item(window, model, on_complete=lambda ok, msg: done.append((ok, msg)))
        assert err == ""
        assert activated == ["new_item_studio"]
        assert lazy.started == [(str(model), "preserve")]
        assert done == [(True, "")]

        # Verify Hub pending mesh handoff delivers onto a newly opened ready Mesh Editor tab.
        staged = SimpleNamespace(seq=4, route="edit", generation=1, token="t", assets=(), textures={})
        launched = []
        window._launch_archive_mesh_editor_for_entry = lambda entry: launched.append(entry.path)
        flow._HUB.bodies = ArchiveBodies(index=SimpleNamespace(
            by_path={"character/a.pac": [SimpleNamespace(path="character/a.pac")]},
            active_entry=lambda p: SimpleNamespace(path="character/a.pac") if p == "character/a.pac" else None,
        ))
        flow._HUB.catalog = ArchiveMeshCatalog(flow._HUB.bodies)
        flow._hand_to_mesh_editor({"seq": 4, "route": "edit", "source_path": "character/a.pac",
                                    "staged": staged, "package": {"parts": []}})
        assert launched == ["character/a.pac"]
        assert "character/a.pac" in flow._HUB.pending_mesh_handoff

        delivered = []
        monkeypatch.setattr(flow, "_deliver_hub_return_to_tab", lambda tab, ev: delivered.append(ev["seq"]))
        tab = SimpleNamespace(current_archive_selection=SimpleNamespace(path="character/a.pac"))
        assert flow.deliver_pending_hub_return_on_ready(tab) is True
        assert delivered == [4]
        assert flow._HUB.pending_mesh_handoff == {}
    finally:
        thread = flow._HUB.thread
        flow.stop_hub()
        if thread is not None:
            _pump(app, thread.isFinished)
        from PySide6.QtCore import QEvent
        from cdmw.workers import thread_lifetime

        _pump(app, lambda: thread_lifetime._reaper is None or thread_lifetime._reaper.held_count() == 0)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_hub_animation_return_opens_clip_editor_and_completes_result(tmp_path, app):
    class LazyPlacementTab:
        def __init__(self):
            self.widget = None
            self.callbacks = []
            self.received = []

        def widget_if_created(self):
            return self.widget

        def when_created(self, cb):
            if self.widget is not None:
                cb(self.widget)
            else:
                self.callbacks.append(cb)

        def materialize(self):
            def _open_return(payload):
                self.received.append(payload)
                cb = payload.get("on_complete")
                if callable(cb):
                    cb(True, "Imported 1 animated bone(s), 1.00 s.")

            self.widget = SimpleNamespace(open_blender_animation_return=_open_return)
            for cb in list(self.callbacks):
                cb(self.widget)
            self.callbacks.clear()

    lazy = LazyPlacementTab()
    activated = []
    window = SimpleNamespace(
        blender_bridge_workspace=tmp_path / "ws",
        placement_studio_tab=lazy,
        _activate_tool_key=lambda key: (activated.append(key), lazy.materialize() if key == "placement_studio" else None),
        set_status_message=lambda *a, **kw: None,
    )
    flow.stop_hub()
    hub = flow.ensure_hub_for_window(window)
    results = []
    orig_send_result = hub.link.send_result
    hub.link.send_result = lambda outcome, **kw: (results.append((outcome, kw)), orig_send_result(outcome, **kw))
    try:
        anim_glb = tmp_path / "edited_anim.glb"
        anim_glb.write_bytes(b"glTF")
        flow._hand_to_clip_editor({
            "seq": 9,
            "glb_path": str(anim_glb),
            "clip_name": "cd_phm_idle",
            "source_path": "character/motion/1_pc/1_phm/cd_phm_idle.paa",
            "skeleton_path": "character/model/1_pc/1_phm/phm_01.pab",
        })
        assert activated == ["placement_studio"]
        assert len(lazy.received) == 1
        assert lazy.received[0]["clip_name"] == "cd_phm_idle"
        assert results == [("applied", {"seq": 9, "reasons": ["Imported 1 animated bone(s), 1.00 s."] })]
    finally:
        thread = flow._HUB.thread
        flow.stop_hub()
        if thread is not None:
            _pump(app, thread.isFinished)
        from PySide6.QtCore import QEvent
        from cdmw.workers import thread_lifetime

        _pump(app, lambda: thread_lifetime._reaper is None or thread_lifetime._reaper.held_count() == 0)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_settings_blender_bridge_shows_version_update_hint(tmp_path, app, monkeypatch):
    import json
    from PySide6.QtWidgets import QLabel
    from cdmw.services.blender_bridge import launcher
    from cdmw.ui.settings_helper_discovery import SettingsHelperDiscoveryMixin

    class DummySettings(SettingsHelperDiscoveryMixin):
        def __init__(self):
            self.blender_executable_path_label = QLabel()
            self.blender_bridge_status_label = QLabel()

    monkeypatch.setattr("cdmw.services.blender_bridge.link.default_workspace", lambda: tmp_path)
    meta = tmp_path / "blender_bridge_install" / "installed_meta.json"
    meta.parent.mkdir(parents=True, exist_ok=True)
    meta.write_text(json.dumps({"addon_version": "1.0.0"}), encoding="utf-8")

    widget = DummySettings()
    widget.refresh_blender_bridge_setup()
    text = widget.blender_bridge_status_label.text()
    assert "Update available" in text
    assert f"v{launcher.addon_version()}" in text

    meta.write_text(json.dumps({"addon_version": launcher.addon_version()}), encoding="utf-8")
    widget.refresh_blender_bridge_setup()
    assert f"v{launcher.addon_version()} installed" in widget.blender_bridge_status_label.text()


def test_send_to_create_new_item_unwraps_rust_tab_and_defers_live_preview(tmp_path, app, monkeypatch) -> None:
    started = []
    panel = SimpleNamespace(
        import_skin_policy=SimpleNamespace(findData=lambda _v: 0, setCurrentIndex=lambda _i: None, currentData=lambda: "preserve"),
        import_model=SimpleNamespace(setChecked=lambda _v: None),
        _start_import=lambda path, pol: started.append((path.name, pol)),
    )
    workflow = SimpleNamespace(_panels_built=True, controller=SimpleNamespace(busy=False), model_panel=panel)
    rust_wrapper = SimpleNamespace(workflow=workflow, widget_if_created=lambda: None)
    import cdmw.ui.shell.lazy_tool_tab as lazy

    monkeypatch.setattr(lazy, "created_tool_widget", lambda _t: rust_wrapper)
    window = SimpleNamespace(shell=SimpleNamespace(new_item_studio_tab=rust_wrapper))
    done = []
    err = flow.send_to_create_new_item(window, tmp_path / "rust_model.glb", on_complete=lambda ok, msg: done.append((ok, msg)))
    assert err == ""
    assert started == [("rust_model.glb", "preserve")]
    assert done == [(True, "")]

    # Hub defer_live_preview handles live_preview_requested on GUI receiver thread.
    flow.stop_hub()
    hub = flow.ensure_hub_for_window(SimpleNamespace(blender_bridge_workspace=tmp_path / "ws_lp", set_status_message=lambda *a, **kw: None))
    try:
        assert hub.defer_live_preview is True
        sent_results = []
        hub.complete_live_preview = lambda req_id, problem="": sent_results.append((req_id, problem))
        monkeypatch.setattr(flow, "_hub_live_preview", lambda: "")
        flow._HUB.receiver.changed(1, {"events": [{"kind": "live_preview_requested", "request_id": 12}]})
        assert sent_results == [(12, "")]
    finally:
        thread = flow._HUB.thread
        flow.stop_hub()
        if thread is not None:
            _pump(app, thread.isFinished)
        from PySide6.QtCore import QEvent
        from cdmw.workers import thread_lifetime

        _pump(app, lambda: thread_lifetime._reaper is None or thread_lifetime._reaper.held_count() == 0)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_hub_return_in_v2_archive_browser_skips_item_set_tabs_and_opens_standalone(tmp_path, app, monkeypatch):
    from cdmw.domain.archives.catalogue import (
        ArchiveAssociationResult,
        ArchiveDurableIdentity,
        ArchiveEntryDto,
        ArchiveEntryRole,
        ArchiveLookupResult,
    )
    from cdmw.domain.archives.catalogue_operations import PrepareEntriesResult, PrepareEntryResult
    from cdmw.domain.archives.catalogue import ArchiveEntryRef
    from cdmw.ui.archive_browser import remote_entry_lookup, remote_preview_dependencies

    class _CatalogueService(QObject):
        batch_ready = Signal(str, str, object)
        result_ready = Signal(str, str, object)
        request_failed = Signal(str, object)
        request_cancelled = Signal(str)
        progress = Signal(str, object)

        def __init__(self) -> None:
            super().__init__()
            self.current_session = SimpleNamespace(
                session_id="sess-v2",
                index_path="C:/Game/index.bin",
                package_root="C:/Game",
            )
            self.requests: list[tuple[str, object, int]] = []
            self.cancelled: list[str] = []

        def find_association_candidates(self, request, *, ui_generation: int) -> str:
            self.requests.append(("assoc", request, ui_generation))
            return f"assoc-{len(self.requests)}"

        def prepare_entries(self, request, *, ui_generation: int, dmm_overlay: bool = True) -> str:
            self.requests.append(("prep", request, ui_generation))
            return f"prep-{len(self.requests)}"

        def cancel(self, request_id: str) -> bool:
            self.cancelled.append(request_id)
            return True

    target_path = "character/model/1_pc/1_phm/weapon/1_onehandsword/cd_phm_01_sword_0109.pac"
    target_dto = ArchiveEntryDto(
        "sess-v2",
        244601,
        ArchiveDurableIdentity(target_path, "c:/game/0009/0.pamt", 0, 244601),
        target_path,
        "C:/Game/0009/0.pamt",
        "C:/Game/0009/0.paz",
        0,
        244601,
        20,
        40,
        0,
        ".pac",
        "0009/0.pamt",
        ArchiveEntryRole.MODEL,
        "model",
        True,
    )

    service = _CatalogueService()
    archive = QObject()
    archive.archive_remote_bridge = SimpleNamespace(displays_v2=True)
    archive.archive_catalogue_service = service
    archive.archive_index = None
    archive.archive_reader = None
    archive.archive_item_display_names = {}

    opened: list[tuple[object, object]] = []
    # Open multi-file item-set tab carrying the same path MUST be skipped so we don't dump a solo return onto a multi-piece set!
    item_set_tab = SimpleNamespace(
        edit_item_set=True,
        standalone_rust_ready=True,
        standalone_rust_authoring_session=SimpleNamespace(),
        current_archive_selection=SimpleNamespace(path=target_path),
    )

    window = SimpleNamespace(
        blender_bridge_workspace=tmp_path / "ws_v2",
        archive=archive,
        mesh_editor_tab=None,
        _mesh_documents=lambda: SimpleNamespace(documents=(item_set_tab,)),
        _launch_archive_mesh_editor_for_entry=lambda *_a: (_ for _ in ()).throw(AssertionError("legacy launcher should not run in v2")),
        _open_archive_mesh_editor_with_dependencies=lambda entry, ctx: opened.append((entry, ctx)),
        set_status_message=lambda *a, **kw: None,
    )

    lookup_callbacks: list[tuple[object, object, object]] = []

    def fake_start_lookup(arch, attr_name, _requests, *, on_done, on_error):
        handle = SimpleNamespace(cancel=lambda: lookup_callbacks.append(("cancel", attr_name, arch)))
        lookup_callbacks.append(("start", on_done, on_error))
        return handle

    monkeypatch.setattr(remote_entry_lookup, "start_live_catalogue_lookup", fake_start_lookup)

    flow.stop_hub()
    hub = flow.ensure_hub_for_window(window)
    results = []
    hub.complete_mesh_return = lambda seq, **kw: results.append((seq, kw))
    try:
        staged = SimpleNamespace(seq=17, route="replacement", generation=1, token="tok17", assets=(), textures={})
        flow._hand_to_mesh_editor({
            "seq": 17,
            "route": "replacement",
            "source_path": target_path,
            "staged": staged,
            "package": {"parts": []},
        })
        assert target_path in flow._HUB.pending_mesh_handoff
        assert opened == []
        _tag, on_done, _on_error = lookup_callbacks[-1]
        on_done(SimpleNamespace(entries=(target_dto,)))

        # Emit association + prepare completion on the dependency provider
        service.result_ready.emit(
            "assoc-1",
            "find_association_candidates",
            ArchiveAssociationResult("sess-v2", target_dto.entry_id, (), 0, False),
        )
        service.result_ready.emit(
            "prep-2",
            "prepare_entry",
            PrepareEntriesResult(
                "sess-v2",
                (
                    PrepareEntryResult(
                        ArchiveEntryRef("sess-v2", target_dto.entry_id, target_dto.identity, target_dto.path),
                        str(tmp_path / "cached_0109.pac"),
                        target_dto.original_size,
                        "sha-0109",
                        "test",
                    ),
                ),
                1,
                1,
                target_dto.original_size,
            ),
        )
        assert len(opened) == 1
        assert opened[0][0].path == target_path
        assert opened[0][1].remote is True
        assert [e.path for e in opened[0][1].entries] == [target_path]

        # Lookup failure cleanly clears pending_mesh_handoff and refuses the seq.
        flow._hand_to_mesh_editor({
            "seq": 18,
            "route": "replacement",
            "source_path": target_path,
            "staged": SimpleNamespace(seq=18, route="replacement", generation=1, token="tok18", assets=(), textures={}),
            "package": {"parts": []},
        })
        _tag, _on_done, on_error = lookup_callbacks[-1]
        on_error("archive offline")
        assert target_path not in flow._HUB.pending_mesh_handoff
        assert results[-1][0] == 18 and results[-1][1]["outcome"] == "refused"
    finally:
        thread = flow._HUB.thread
        flow.stop_hub()
        if thread is not None:
            _pump(app, thread.isFinished)
        from PySide6.QtCore import QEvent
        from cdmw.workers import thread_lifetime

        _pump(app, lambda: thread_lifetime._reaper is None or thread_lifetime._reaper.held_count() == 0)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()

