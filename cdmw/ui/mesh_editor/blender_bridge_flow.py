"""Mesh Editor glue for the Blender Bridge.

The Rust panel issues `blender_bridge_*` commands; this module prepares
them on the UI thread (Blender's saved program, the workspace), owns the
link's poll worker, and pushes `blender_bridge` state to a helper that
advertised it. All link I/O runs on the worker or the command worker.
"""

from __future__ import annotations

from typing import Any, Mapping

from PySide6.QtCore import QObject, QThread, Slot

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
        from cdmw.ui.new_item.blender_setting import blender_for_fbx

        args["_blender"] = blender_for_fbx()
        args["_workspace"] = str(workspace_for(tab))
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
    push_state(tab, controller.state())
    if controller.link is None:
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


__all__ = ["after_command", "helper_supports_bridge", "prepare_blender_bridge_event", "push_state", "shutdown",
           "start_polling", "stop_polling", "workspace_for"]
