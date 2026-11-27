"""Mesh Editor glue for the Blender Bridge.

The Rust panel issues `blender_bridge_*` commands; this module prepares
them on the UI thread (Blender's saved program, the workspace), owns the
link's poll worker, and pushes `blender_bridge` state to a helper that
advertised it. All link I/O runs on the worker or the command worker.
"""

from __future__ import annotations

from typing import Any, Mapping

from PySide6.QtCore import QObject, QThread, Signal, Slot

from cdmw.services.mesh_rust_contract import RUST_HOST_BLENDER_BRIDGE_CAPABILITY

_STATE_ATTR = "_blender_bridge_flow_state"


class _Receiver(QObject):
    """Lives on the tab's (GUI) thread, so the worker's signals arrive queued."""

    def __init__(self, tab) -> None:
        super().__init__(tab)
        self._tab = tab

    @Slot(int, object)
    def changed(self, generation, payload) -> None:
        _deliver(self._tab, generation, payload)

    @Slot(int, str)
    def failed(self, generation, text) -> None:
        _failed(self._tab, generation, text)


class _FlowState:
    def __init__(self) -> None:
        self.receiver: _Receiver | None = None
        self.thread: QThread | None = None
        self.worker = None
        self.generation = 0
        self.controller = None
        self.last_state: dict[str, Any] | None = None


def _state(tab) -> _FlowState:
    state = getattr(tab, _STATE_ATTR, None)
    if state is None:
        state = _FlowState()
        setattr(tab, _STATE_ATTR, state)
    return state


def helper_supports_bridge(tab) -> bool:
    return RUST_HOST_BLENDER_BRIDGE_CAPABILITY in tuple(getattr(tab, "standalone_rust_capabilities", ()) or ())


def workspace_for(tab):
    override = getattr(tab, "blender_bridge_workspace", None)
    if override:
        return override
    from cdmw.services.blender_bridge.link import default_workspace

    return default_workspace()


def prepare_blender_bridge_event(tab, session, event: Mapping[str, Any]) -> dict[str, Any]:
    """Add what only the UI thread knows to a bridge command, before its worker runs."""

    event = dict(event)
    args = dict(event.get("arguments") or {})
    command = str(event.get("command", ""))
    if command.startswith("blender_bridge_"):
        from PySide6.QtWidgets import QApplication, QWidget
        from cdmw.ui.new_item.blender_setting import blender_for_fbx, prompt_for_blender_executable

        blender = blender_for_fbx()
        if not blender and command in {"blender_bridge_edit", "blender_bridge_install"}:
            if isinstance(tab, QWidget) and QApplication.platformName() != "offscreen":
                blender = prompt_for_blender_executable(tab)
        args["_blender"] = blender
        args["_workspace"] = str(workspace_for(tab))
        args["_archive_source"] = archive_source_for(tab)
    elif command == "replacement_choose" and args.get("blender_bridge_token"):
        controller = getattr(session, "blender_bridge", None)
        if controller is None:
            raise ValueError("The Blender link closed before the replacement started.")
        staged = controller.replacement_handoff(str(args.pop("blender_bridge_token")))
        from cdmw.ui.mesh_editor import replacement_flow

        # The replacement chooser takes this file in place of its file dialog.
        replacement_flow.source_path_override = str(staged.assets[0].glb)
        args["scope"] = args.get("scope") or "entire"
    event["arguments"] = args
    return event


def archive_source_for(tab):
    """The loaded archives' index for a worker to open (UI thread only); None when none are loaded."""

    from cdmw.ui.mesh_editor.replacement_flow import _resident_archive_source

    owner = tab.window() if hasattr(tab, "window") else None
    owner = getattr(owner, "owner", owner)  # a detached tool window's main window
    try:
        return _resident_archive_source(owner)
    except Exception:  # noqa: BLE001 - poses and bodies then say no archives are loaded
        return None


def after_command(tab, event: Mapping[str, Any], response: Mapping[str, Any]) -> None:
    """After a command the helper accepted: push bridge state, and poll once a link exists.

    Failed commands arrive on the worker's error signal, never here, so a
    finished `replacement_apply` means the handed-off replacement exists.
    """

    command = str(event.get("command", ""))
    session = getattr(tab, "standalone_rust_authoring_session", None)
    controller = getattr(session, "blender_bridge", None)
    if controller is None:
        return
    if command in {"replacement_apply", "replacement_cancel"} and getattr(controller, "handoff_seq", None) is not None:
        controller.complete_replacement(applied=command == "replacement_apply")
    elif not command.startswith("blender_bridge_"):
        return
    # Apply (or a Fast Apply inside Review) leaves its UI-thread work on the controller.
    pending = controller.take_after_apply() if hasattr(controller, "take_after_apply") else None
    if pending:
        problems = apply_textures_to_dock(tab, pending.get("textures") or ())
        for text in problems:
            tab.status_message_requested.emit(f"Blender Bridge: {text}", True)
        if pending.get("live_edit"):
            from cdmw.services.blender_bridge.live_link import preview_in_live_edit

            problem = preview_in_live_edit(tab)
            if problem:
                tab.status_message_requested.emit(f"Blender Bridge: {problem}", True)
    push_state(tab, controller.state())
    if controller.link is None:
        return
    if not hasattr(controller.link, "mailbox"):
        return
    flow = _state(tab)
    if flow.controller is controller and flow.worker is not None and not flow.worker.is_stopping():
        return
    start_polling(tab, controller)


def start_polling(tab, controller) -> None:
    from cdmw.workers.blender_bridge_workers import BlenderBridgePollWorker
    from cdmw.workers.thread_lifetime import release_worker_after_thread

    flow = _state(tab)
    stop_polling(tab)
    flow.generation += 1
    flow.controller = controller
    session = getattr(tab, "standalone_rust_authoring_session", None)

    def revision():
        try:
            return int(session.shadow_service.session_view(session.shadow_session_id).revision)
        except Exception:  # noqa: BLE001 - a closing session has no revision
            return None

    worker = BlenderBridgePollWorker(controller, flow.generation, revision=revision)
    # No parent: the reaper (release_worker_after_thread) keeps the thread and worker until the
    # thread has ended, so a tab closed mid-poll never destroys a running QThread.
    thread = QThread()
    worker.moveToThread(thread)
    thread.started.connect(worker.run)
    if flow.receiver is None:
        flow.receiver = _Receiver(tab)
    worker.changed.connect(flow.receiver.changed)
    worker.failed.connect(flow.receiver.failed)
    worker.finished.connect(thread.quit)
    release_worker_after_thread(thread, worker)
    thread.finished.connect(thread.deleteLater)
    flow.thread, flow.worker = thread, worker
    thread.start(QThread.LowPriority)


def stop_polling(tab) -> None:
    """Nonblocking: ask the worker to stop; its thread ends within one interval."""

    flow = _state(tab)
    flow.generation += 1
    worker, flow.worker, flow.thread = flow.worker, None, None
    if worker is not None:
        worker.stop()


def _deliver(tab, generation: int, payload: Mapping[str, Any]) -> None:
    flow = _state(tab)
    if int(generation) != flow.generation or getattr(tab, "standalone_rust_closing", False):
        return
    state = dict(payload.get("state") or {})
    flow.last_state = state
    push_state(tab, state)
    for event in payload.get("events", ()):
        text = str(event.get("text", "") or "")
        if event.get("kind") in {"faulted", "blender_missing", "blender_closed"} and text:
            tab.status_message_requested.emit(f"Blender Bridge: {text}", True)


def _failed(tab, generation: int, text: str) -> None:
    if int(generation) == _state(tab).generation:
        tab.status_message_requested.emit(f"Blender Bridge stopped: {text}", True)


def push_state(tab, state: Mapping[str, Any]) -> bool:
    if not helper_supports_bridge(tab):
        return False
    return bool(tab._send_rust_message(tab._rust_host_message("blender_bridge", request_id=0,
                                                                 extra={"state": dict(state)})))


def shutdown(tab) -> None:
    """Tab or helper closing: stop polling and tell Blender the link is closing. Blender keeps running."""

    flow = _state(tab)
    controller = flow.controller
    stop_polling(tab)
    flow.controller = None
    if controller is not None:
        try:
            controller.close()
        except OSError:
            pass


# -- the Blender-first hub ------------------------------------------------------------

def _dmm_library():
    from cdmw.services.dmm_character_mods import scan_character_library

    return scan_character_library()


class _Hub:
    """One per process: the always-on hub link, its poll worker, and handoffs into CDMW tabs."""

    def __init__(self) -> None:
        self.bodies = None
        self.catalog = None
        self.hub = None
        self.worker = None
        self.thread = None
        self.receiver = None
        self.window = None
        self.tab = None
        self.pending_mesh_handoff: dict[str, dict[str, Any]] = {}
        self.about_to_quit_connected = False


_HUB = _Hub()


class _HubReceiver(QObject):
    mesh_handoff_ready = Signal(object, object, object)

    def __init__(self) -> None:
        super().__init__()
        self.mesh_handoff_ready.connect(self._on_mesh_handoff_ready)

    @Slot(int, object)
    def changed(self, _generation, payload) -> None:
        for event in payload.get("events", ()):
            kind = event.get("kind")
            if kind == "new_item_ready":
                _hand_to_new_item(event)
            elif kind == "hub_mesh_return_ready":
                _hand_to_mesh_editor(event)
            elif kind == "hub_animation_return_ready":
                _hand_to_clip_editor(event)
            elif kind in {"rig_refused", "refused"} and _HUB.tab is not None:
                _HUB.tab.status_message_requested.emit(f"Blender Bridge: {event.get('text', '')}", True)

    @Slot(int, str)
    def failed(self, _generation, text) -> None:
        if _HUB.tab is not None:
            _HUB.tab.status_message_requested.emit(f"Blender Bridge hub stopped: {text}", True)

    @Slot(object, object, object)
    def _on_mesh_handoff_ready(self, tab, state, text) -> None:
        if tab is not None and isinstance(state, Mapping):
            push_state(tab, state)
        if text:
            _emit_hub_status(str(text), is_error=False)


def _unwrap_main_window(owner):
    from cdmw.ui.shell.tab_registry import DetachedToolWindow

    return owner.owner if isinstance(owner, DetachedToolWindow) else owner


def _archive_source_from_window(window):
    from cdmw.ui.mesh_editor.replacement_flow import _resident_archive_source

    main = _unwrap_main_window(window)
    try:
        return _resident_archive_source(main)
    except Exception:  # noqa: BLE001 - archives may not be loaded yet
        return None


def _display_names_from_window(window) -> Mapping[str, str]:
    main = _unwrap_main_window(window)
    archive = getattr(main, "archive", None)
    names = getattr(archive, "archive_item_display_names", None)
    return dict(names) if isinstance(names, Mapping) else {}


def _present_window(window) -> None:
    main = _unwrap_main_window(window)
    present = getattr(main, "_present_main_window", None)
    if callable(present):
        try:
            present("blender_bridge")
            return
        except Exception:  # noqa: BLE001
            pass
    for attr in ("show", "raise_", "activateWindow"):
        fn = getattr(main, attr, None)
        if callable(fn):
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass


def _emit_hub_status(text: str, *, is_error: bool = False) -> None:
    if _HUB.tab is not None:
        try:
            _HUB.tab.status_message_requested.emit(text, is_error)
            return
        except Exception:  # noqa: BLE001
            pass
    main = _unwrap_main_window(_HUB.window) if _HUB.window is not None else None
    setter = getattr(main, "set_status_message", None)
    if callable(setter):
        try:
            setter(text, error=is_error)
        except Exception:  # noqa: BLE001
            pass


def open_asset_resolver(tab, bodies=None):
    """Kliff, Damiane, Oongka and DMM bodies from the archives; `open_asset` from this Mesh Editor."""

    def resolve(target):
        from cdmw.services.blender_bridge.hub import OPEN_ASSET

        current = _HUB.tab or tab
        session = getattr(current, "standalone_rust_authoring_session", None)
        if target != OPEN_ASSET:
            if bodies is None:
                return "Load the game archives in CDMW first."
            return bodies.resolve(target)
        if session is None:
            return "No mesh is open in the Mesh Editor."
        service, session_id = session.shadow_service, session.shadow_session_id
        mesh = service.working_mesh(session_id, clone=True)
        skeleton = getattr(service._session(session_id), "skeleton", None) or getattr(mesh, "interchange_skeleton", None)
        if skeleton is None:
            return "The open mesh has no skeleton to send."
        return mesh, skeleton

    return resolve


def ensure_hub_for_window(window, *, workspace=None):
    """Start the always-on Blender Bridge Hub for the main CDMW window."""

    main = _unwrap_main_window(window)
    if _HUB.hub is not None:
        _HUB.window = main
        refresh_hub_archive_source(main)
        return _HUB.hub
    from PySide6.QtCore import QCoreApplication

    from cdmw.services.blender_bridge.bodies import ArchiveBodies
    from cdmw.services.blender_bridge.catalog import ArchiveMeshCatalog
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub
    from cdmw.services.blender_bridge.link import default_workspace
    from cdmw.workers.blender_bridge_workers import BlenderBridgePollWorker
    from cdmw.workers.thread_lifetime import release_worker_after_thread

    ws = workspace or getattr(main, "blender_bridge_workspace", None) or default_workspace()
    from cdmw.services.blender_bridge.daemon import read_saved_paths
    from cdmw.services.blender_bridge.exporter import BlenderDirectExporter

    _HUB.window = main
    _HUB.bodies = ArchiveBodies(_archive_source_from_window(main), dmm_library=_dmm_library)
    _HUB.catalog = ArchiveMeshCatalog(_HUB.bodies, display_names=lambda: _display_names_from_window(_HUB.window))
    cfg_game, cfg_dmm = read_saved_paths()
    src_root = str(getattr(_HUB.bodies.source, "package_root", "") or "")
    _HUB.hub = BlenderBridgeHub(
        ws,
        resolve_body=open_asset_resolver(None, _HUB.bodies),
        list_targets=_HUB.bodies.targets,
        catalog=_HUB.catalog,
        exporter=BlenderDirectExporter(),
        game_root=src_root or (str(cfg_game) if cfg_game else ""),
        dmm_mods_root=str(cfg_dmm) if cfg_dmm else "",
        live_preview_handler=lambda _body: _hub_live_preview(),
    )
    _HUB.receiver = _HubReceiver()
    worker = BlenderBridgePollWorker(_HUB.hub, 1, interval=0.15)
    thread = QThread()
    worker.moveToThread(thread)
    thread.started.connect(worker.run)
    worker.changed.connect(_HUB.receiver.changed)
    worker.failed.connect(_HUB.receiver.failed)
    worker.finished.connect(thread.quit)
    release_worker_after_thread(thread, worker)
    thread.finished.connect(thread.deleteLater)
    _HUB.worker, _HUB.thread = worker, thread
    app = QCoreApplication.instance()
    if app is not None and not _HUB.about_to_quit_connected:
        app.aboutToQuit.connect(stop_hub)
        _HUB.about_to_quit_connected = True
    thread.start(QThread.LowPriority)
    return _HUB.hub


def _hub_live_preview() -> str:
    if _HUB.tab is None:
        return "Open a mesh in CDMW Mesh Editor first to preview live edits in game."
    from cdmw.services.blender_bridge.live_link import preview_in_live_edit

    return preview_in_live_edit(_HUB.tab)


def refresh_hub_archive_source(window=None) -> None:
    """Update the running hub when the main window finishes loading or changing archives."""

    if _HUB.hub is None or _HUB.bodies is None:
        return
    main = _unwrap_main_window(window or _HUB.window)
    if main is None:
        return
    _HUB.window = main
    source = _archive_source_from_window(main)
    if _HUB.bodies.source != source:
        _HUB.bodies.set_source(source)
        _HUB.hub.game_root = str(getattr(source, "package_root", "") or _HUB.hub.game_root or "")
        _HUB.hub.notify_archives_changed()


def ensure_hub(tab):
    """Attach an open Mesh Editor tab to the running hub (starting it if needed)."""

    if _HUB.hub is not None:
        _HUB.tab = tab
        if hasattr(tab, "window"):
            _HUB.window = _unwrap_main_window(tab.window()) or _HUB.window
        refresh_hub_archive_source(_HUB.window)
        return _HUB.hub
    if not helper_supports_bridge(tab):
        return None
    from PySide6.QtCore import QCoreApplication

    from cdmw.services.blender_bridge.bodies import ArchiveBodies
    from cdmw.services.blender_bridge.catalog import ArchiveMeshCatalog
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub
    from cdmw.workers.blender_bridge_workers import BlenderBridgePollWorker
    from cdmw.workers.thread_lifetime import release_worker_after_thread

    _HUB.tab = tab
    if hasattr(tab, "window"):
        _HUB.window = _unwrap_main_window(tab.window())
    _HUB.bodies = ArchiveBodies(archive_source_for(tab), dmm_library=_dmm_library)
    _HUB.catalog = ArchiveMeshCatalog(_HUB.bodies, display_names=lambda: _display_names_from_window(_HUB.window))
    _HUB.hub = BlenderBridgeHub(
        workspace_for(tab),
        resolve_body=open_asset_resolver(tab, _HUB.bodies),
        list_targets=_HUB.bodies.targets,
        catalog=_HUB.catalog,
    )
    _HUB.receiver = _HubReceiver()
    worker = BlenderBridgePollWorker(_HUB.hub, 1, interval=0.15)
    thread = QThread()
    worker.moveToThread(thread)
    thread.started.connect(worker.run)
    worker.changed.connect(_HUB.receiver.changed)
    worker.failed.connect(_HUB.receiver.failed)
    worker.finished.connect(thread.quit)
    release_worker_after_thread(thread, worker)
    thread.finished.connect(thread.deleteLater)
    _HUB.worker, _HUB.thread = worker, thread
    app = QCoreApplication.instance()
    if app is not None and not _HUB.about_to_quit_connected:
        app.aboutToQuit.connect(stop_hub)
        _HUB.about_to_quit_connected = True
    thread.start(QThread.LowPriority)
    return _HUB.hub


def stop_hub() -> None:
    worker, thread, hub, receiver = _HUB.worker, _HUB.thread, _HUB.hub, _HUB.receiver
    _HUB.worker = _HUB.thread = _HUB.hub = _HUB.catalog = _HUB.bodies = _HUB.receiver = None
    _HUB.pending_mesh_handoff.clear()
    if worker is not None:
        worker.stop()
    if receiver is not None:
        try:
            receiver.deleteLater()
        except RuntimeError:
            pass
    if hub is not None:
        try:
            hub.close()
        except OSError:
            pass
    if thread is not None and thread is not QThread.currentThread():
        try:
            thread.quit()
        except RuntimeError:
            pass


def _start_new_item_import(page, path) -> str:
    from pathlib import Path as _Path

    if getattr(page.controller, "busy", False):
        return "Create New Item is busy; send the model again when it finishes."
    panel = page.model_panel
    index = panel.import_skin_policy.findData("preserve")
    if index >= 0:
        panel.import_skin_policy.setCurrentIndex(index)
    panel.import_model.setChecked(True)
    panel._start_import(_Path(path), panel.import_skin_policy.currentData())
    return ""


def send_to_create_new_item(window, path, *, on_complete=None) -> str:
    """Open Blender's model in Create New Item with Keep Imported Weights; auto-opens the tab if closed."""

    from PySide6.QtCore import QTimer

    from cdmw.ui.shell.lazy_tool_tab import created_tool_widget

    shell = getattr(window, "shell", None) or window
    tab = getattr(shell, "new_item_studio_tab", None)
    if tab is None:
        return "Create New Item is unavailable in this window."
    page = created_tool_widget(tab)
    if page is not None and getattr(page, "_panels_built", False):
        problem = _start_new_item_import(page, path)
        if callable(on_complete):
            on_complete(not problem, problem)
        return problem

    _present_window(window)
    activate = getattr(shell, "_activate_tool_key", None)
    if callable(activate):
        activate("new_item_studio")
    else:
        request_widget = getattr(tab, "request_widget", None)
        if callable(request_widget):
            request_widget(require_visible=False)

    def _finish_when_panels_ready(widget, attempts: int = 0) -> None:
        if getattr(widget, "_panels_built", False):
            problem = _start_new_item_import(widget, path)
            if callable(on_complete):
                on_complete(not problem, problem)
            return
        if attempts >= 200:
            if callable(on_complete):
                on_complete(False, "Create New Item took too long to prepare.")
            return
        QTimer.singleShot(50, lambda w=widget, n=attempts + 1: _finish_when_panels_ready(w, n))

    when_created = getattr(tab, "when_created", None)
    if callable(when_created):
        when_created(_finish_when_panels_ready)
    elif page is not None:
        _finish_when_panels_ready(page)
    else:
        return "Open Create New Item first, then send the model from Blender again."
    return ""


def _hand_to_new_item(event) -> None:
    hub, tab, window = _HUB.hub, _HUB.tab, _HUB.window
    if hub is None:
        return
    target_window = window or (tab.window() if tab is not None and hasattr(tab, "window") else None)
    if target_window is None:
        hub.complete_new_item(accepted=False, reason="CDMW's window is closed.")
        _emit_hub_status("CDMW's window is closed.", is_error=True)
        return

    def done(accepted: bool, reason: str) -> None:
        if _HUB.hub is not None:
            _HUB.hub.complete_new_item(accepted=accepted, reason=reason)
        _emit_hub_status(reason or "Opened Blender's model in Create New Item.", is_error=not accepted)

    problem = send_to_create_new_item(target_window, event["path"], on_complete=done)
    if problem:
        done(False, problem)


def send_to_clip_editor(window, event: Mapping[str, Any], *, on_complete=None) -> str:
    """Open Blender's edited animation in Motion & Combat > Clip Editor."""

    from cdmw.ui.shell.lazy_tool_tab import created_tool_widget

    shell = getattr(window, "shell", None) or window
    tab = getattr(shell, "placement_studio_tab", None)
    if tab is None:
        return "Motion & Combat is unavailable in this window."
    payload = {
        "glb_path": str(event.get("glb_path") or ""),
        "clip_name": str(event.get("clip_name") or ""),
        "source_path": str(event.get("source_path") or ""),
        "skeleton_path": str(event.get("skeleton_path") or ""),
        "on_complete": on_complete,
    }
    _present_window(window)
    widget = created_tool_widget(tab)
    if widget is not None and hasattr(widget, "open_blender_animation_return"):
        widget.open_blender_animation_return(payload)
        return ""
    activate = getattr(shell, "_activate_tool_key", None)
    if callable(activate):
        activate("placement_studio")
    else:
        request_widget = getattr(tab, "request_widget", None)
        if callable(request_widget):
            request_widget(require_visible=False)
    when_created = getattr(tab, "when_created", None)
    if callable(when_created):
        def _deliver(studio_tab) -> None:
            fn = getattr(studio_tab, "open_blender_animation_return", None)
            if callable(fn):
                fn(payload)
            elif callable(on_complete):
                on_complete(False, "Motion & Combat could not accept Blender's animation.")

        when_created(_deliver)
        return ""
    return "Open Motion & Combat first, then send the animation from Blender again."


def _hand_to_clip_editor(event: Mapping[str, Any]) -> None:
    hub, tab, window = _HUB.hub, _HUB.tab, _HUB.window
    if hub is None:
        return
    seq = int(event["seq"])
    target_window = window or (tab.window() if tab is not None and hasattr(tab, "window") else None)
    if target_window is None:
        hub.complete_animation_return(seq, outcome="refused", reasons=["CDMW's window is closed."])
        _emit_hub_status("CDMW's window is closed.", is_error=True)
        return

    def done(accepted: bool, reason: str) -> None:
        if _HUB.hub is not None:
            _HUB.hub.complete_animation_return(
                seq,
                outcome="applied" if accepted else "refused",
                reasons=[reason] if reason else [],
            )
        _emit_hub_status(reason or "Opened Blender's animation in Clip Editor.", is_error=not accepted)

    problem = send_to_clip_editor(target_window, event, on_complete=done)
    if problem:
        done(False, problem)


def _deliver_hub_return_to_tab(tab, event: Mapping[str, Any]) -> None:
    """Attach a staged Hub return to a ready Mesh Editor tab off the UI thread."""

    import threading

    from cdmw.services.blender_bridge.controller import BlenderBridgeController

    session = getattr(tab, "standalone_rust_authoring_session", None)
    hub = _HUB.hub
    if session is None or hub is None:
        return
    controller = getattr(session, "blender_bridge", None)
    if controller is None:
        controller = BlenderBridgeController(workspace_for(tab))
        session.blender_bridge = controller
    staged = event["staged"]
    package = event["package"]
    seq = int(event["seq"])

    def work():
        try:
            state = controller.adopt_hub_return(
                session,
                staged,
                package,
                hub_link=hub.link,
                on_result=hub.complete_mesh_return,
            )
        except Exception as exc:  # noqa: BLE001
            hub.complete_mesh_return(seq, outcome="refused", reasons=[str(exc)])
            if _HUB.receiver is not None:
                _HUB.receiver.mesh_handoff_ready.emit(tab, None, f"Blender Bridge: {exc}")
            return
        if _HUB.receiver is not None:
            _HUB.receiver.mesh_handoff_ready.emit(
                tab,
                state,
                "Blender sent edits — review and Apply in Mesh Editor > Output > Blender Bridge.",
            )

    threading.Thread(target=work, name="blender-bridge-handoff", daemon=True).start()


def _hand_to_mesh_editor(event: Mapping[str, Any]) -> None:
    hub, window, tab = _HUB.hub, _HUB.window, _HUB.tab
    if hub is None:
        return
    seq = int(event["seq"])
    source_path = str(event.get("source_path") or "")
    norm = source_path.replace("\\", "/").strip("/").lower()
    target_window = _unwrap_main_window(window or (tab.window() if tab is not None and hasattr(tab, "window") else None))
    if target_window is None:
        hub.complete_mesh_return(seq, outcome="refused", reasons=["CDMW's window is closed."])
        return
    _present_window(target_window)

    # Check if an open, ready Mesh Editor tab is already editing this exact archive mesh.
    from cdmw.ui.shell.lazy_tool_tab import created_tool_widget

    shell = getattr(target_window, "shell", None) or target_window
    editor_container = getattr(shell, "mesh_editor_tab", None)
    editor_tab = created_tool_widget(editor_container) if editor_container is not None else tab
    current_entry = getattr(editor_tab, "current_archive_selection", None) if editor_tab is not None else None
    current_norm = str(getattr(current_entry, "path", "") or "").replace("\\", "/").strip("/").lower()
    if (
        editor_tab is not None
        and getattr(editor_tab, "standalone_rust_ready", False)
        and getattr(editor_tab, "standalone_rust_authoring_session", None) is not None
        and current_norm == norm
    ):
        activate = getattr(shell, "_activate_tool_widget", None)
        if callable(activate) and editor_container is not None:
            activate(editor_container)
        _deliver_hub_return_to_tab(editor_tab, event)
        return

    entry = _HUB.bodies.entry(norm) if _HUB.bodies is not None else None
    launcher_fn = getattr(shell, "_launch_archive_mesh_editor_for_entry", None)
    if entry is None or not callable(launcher_fn):
        hub.complete_mesh_return(seq, outcome="refused",
                                 reasons=["Could not open that mesh in Mesh Editor; open it in CDMW first."])
        _emit_hub_status("Blender Bridge: could not open that mesh in Mesh Editor.", is_error=True)
        return
    _HUB.pending_mesh_handoff[norm] = dict(event)
    try:
        launcher_fn(entry)
    except Exception as exc:  # noqa: BLE001
        _HUB.pending_mesh_handoff.pop(norm, None)
        hub.complete_mesh_return(seq, outcome="refused", reasons=[str(exc)])
        _emit_hub_status(f"Blender Bridge: {exc}", is_error=True)


def deliver_pending_hub_return_on_ready(tab) -> bool:
    """When Mesh Editor finishes opening a mesh launched by a Hub return, attach its review."""

    if not _HUB.pending_mesh_handoff or _HUB.hub is None:
        return False
    entry = getattr(tab, "current_archive_selection", None)
    norm = str(getattr(entry, "path", "") or "").replace("\\", "/").strip("/").lower()
    if not norm:
        return False
    event = _HUB.pending_mesh_handoff.pop(norm, None)
    if event is None:
        return False
    _HUB.tab = tab
    _deliver_hub_return_to_tab(tab, event)
    return True


#: Bridge role -> the Texture Editor channels it may land on.
ROLE_CHANNELS = {"albedo": {"base", "base_color", "basecolor", "albedo", "diffuse"}, "normal": {"normal"},
                 "roughness_metallic": {"material", "mask", "roughness_metallic"}, "emissive": {"emissive"},
                 "alpha_cutout": {"alpha", "opacity"}}


def apply_textures_to_dock(tab, textures) -> list[str]:
    """Put Blender's role PNGs into the open Texture Editor tabs; one Undo step each there.

    Returns what could not be placed and why. A texture lands only on the one
    open Texture Editor target of its channel; none or several is refused.
    """

    import numpy as np
    from PIL import Image

    dock = getattr(getattr(tab, "standalone_workspace", None), "texture_tools_dock", None)
    targets = list(getattr(dock, "_targets", {}).values()) if dock is not None else []
    problems = []
    for row in textures:
        role = str(row["key"]).split(":", 2)[2]
        if role == "roughness_metallic":
            problems.append("roughness_metallic: Blender's glTF metallic-roughness map is not laid out like the "
                            "game's material map, so CDMW does not paste it; edit that map in the Texture Editor.")
            continue
        matches = [t for t in targets if str(getattr(t, "channel", "")).lower() in ROLE_CHANNELS.get(role, set())]
        if len(matches) != 1:
            problems.append(f"{role}: open {'that' if not matches else 'only one'} texture in the Texture Editor "
                            "first, then apply again.")
            continue
        with Image.open(row["path"]) as image:
            rgba = np.asarray(image.convert("RGBA"), dtype=np.uint8).copy()
        target = matches[0]
        if not dock.sync_external_texture_edit(target.session_id, target.source_sha256, rgba, label="Blender texture"):
            problems.append(f"{role}: the Texture Editor did not take it.")
    return problems


#: CDMW texture roles (Texture Editor channels) -> bridge roles Blender reloads. The game's
#: material map is not glTF metallic-roughness, so it is not sent.
CHANNEL_ROLES = {"base": "albedo", "basecolor": "albedo", "base_color": "albedo", "albedo": "albedo",
                 "diffuse": "albedo", "normal": "normal", "emissive": "emissive"}
TEXTURE_PUSH_DELAY_MS = 750


def forward_texture_edit(tab, source_sha256: str, image) -> bool:
    """After a Texture Editor edit on a linked asset, send its pixels to Blender (debounced).

    The live DDS CDMW writes for its own viewport is uncompressed RGBA8 of these
    same pixels, so the role PNG is made from the edited image, not decoded back.
    """

    from PySide6.QtCore import QTimer

    session = getattr(tab, "standalone_rust_authoring_session", None)
    controller = getattr(session, "blender_bridge", None)
    link = getattr(controller, "link", None)
    if controller is None or link is None or link.status.state != "connected":
        return False
    live = getattr(tab, "_live_texture_updates", None)
    source = getattr(live, "sources", {}).get(source_sha256) if live is not None else None
    role = CHANNEL_ROLES.get(str(getattr(source, "role", "")).replace(" ", "").lower())
    if role is None:
        return False
    users = set(getattr(source, "users", ()) or ())
    parts = [int(row["part_index"]) for row in link.package.get("parts", ()) if str(row.get("name")) in users]
    if not parts:
        return False
    flow = _state(tab)
    pending = getattr(flow, "texture_pending", None)
    if pending is None:
        flow.texture_pending = pending = {}
        flow.texture_timer = QTimer()
        flow.texture_timer.setSingleShot(True)
        flow.texture_timer.timeout.connect(lambda: _flush_textures(tab))
    pending[source_sha256] = (role, parts, image.copy())
    flow.texture_timer.start(TEXTURE_PUSH_DELAY_MS)
    return True


def _flush_textures(tab) -> None:
    import threading

    import numpy as np

    from cdmw.ui.mesh_editor.live_texture_updates import image_rgba8

    flow = _state(tab)
    pending, flow.texture_pending = dict(getattr(flow, "texture_pending", {}) or {}), {}
    session = getattr(tab, "standalone_rust_authoring_session", None)
    controller = getattr(session, "blender_bridge", None)
    if controller is None or not pending:
        return
    entries = []
    for role, parts, image in pending.values():
        width, height, data = image_rgba8(image)  # QImage work stays on the UI thread
        rgba = np.frombuffer(data, dtype=np.uint8).reshape(height, width, 4).copy()
        entries.extend({"role": role, "part_index": part, "rgba": rgba} for part in parts)

    def send():
        try:
            controller.send_texture_update(entries)
        except Exception:  # noqa: BLE001 - Blender closed in the meantime; the next edit retries
            pass

    threading.Thread(target=send, name="blender-bridge-textures", daemon=True).start()


__all__ = ["after_command", "forward_texture_edit", "apply_textures_to_dock", "deliver_pending_hub_return_on_ready",
           "ensure_hub", "ensure_hub_for_window", "open_asset_resolver", "refresh_hub_archive_source",
           "send_to_create_new_item", "stop_hub", "helper_supports_bridge", "prepare_blender_bridge_event",
           "push_state", "shutdown", "start_polling", "stop_polling", "workspace_for"]
