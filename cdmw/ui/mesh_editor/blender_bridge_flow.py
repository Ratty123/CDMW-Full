"""Mesh Editor glue for the Blender Bridge.

The Rust panel issues `blender_bridge_*` commands; this module prepares
them on the UI thread (Blender's saved program, the workspace), owns the
link's poll worker, and pushes `blender_bridge` state to a helper that
advertised it. All link I/O runs on the worker or the command worker.
"""

from __future__ import annotations

import threading
from typing import Any, Callable, Mapping

from PySide6.QtCore import QObject, QThread, Signal, Slot

from cdmw.services.blender_bridge.texture_batch import CHANNELS as ROLE_CHANNELS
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
        from PySide6.QtWidgets import QApplication
        from cdmw.ui.mesh_editor.replacement_flow import _dialog_parent
        from cdmw.ui.new_item.blender_setting import blender_for_fbx, prompt_for_blender_executable

        blender = blender_for_fbx()
        if not blender and command in {"blender_bridge_edit", "blender_bridge_install"}:
            parent_widget = _dialog_parent(tab)
            if parent_widget is not None and QApplication.platformName() != "offscreen":
                blender = prompt_for_blender_executable(parent_widget)
        args["_blender"] = blender
        args["_workspace"] = str(workspace_for(tab))
        args["_archive_source"] = archive_source_for(tab)
        if command == "blender_bridge_apply":
            controller = getattr(session, "blender_bridge", None)
            staged = getattr(controller, "staged", None)
            if getattr(staged, "textures", None):
                args["_texture_context"] = _texture_context(tab)
            if getattr(staged, "route", "") == "replacement":
                from cdmw.ui.archive_browser.workflow_dependencies import archive_workflow_dependency_context
                entry = tab._current_target_entry()
                if entry is not None:
                    args["_archive_entry"] = entry
                    args["_archive_dependencies"] = (getattr(tab, "archive_session_dependencies", None)
                                                     or archive_workflow_dependency_context(tab.window(), entry))
    elif command == "replacement_choose" and args.get("blender_bridge_token"):
        controller = getattr(session, "blender_bridge", None)
        if controller is None:
            raise ValueError("The Blender link closed before the replacement started.")
        revision = int(session.shadow_service.session_view(session.shadow_session_id).revision)
        staged = controller.replacement_handoff(str(args.pop("blender_bridge_token")), mesh_revision=revision)
        for warn_text in controller.take_handoff_warnings():
            tab.status_message_requested.emit(f"Blender Bridge: {warn_text}", False)
        shadow_svc = getattr(session, "shadow_service", None)
        shadow_id = getattr(session, "shadow_session_id", None)
        shadow_sess = shadow_svc._session(shadow_id) if shadow_svc is not None and shadow_id else None
        from cdmw.services.mesh_asset_context import is_item_set

        refit_ctx = getattr(shadow_sess, "archive_refit_context", None) if shadow_sess is not None else None
        if is_item_set(refit_ctx):
            from pathlib import Path as _Path

            pkg = dict(getattr(getattr(controller, "link", None), "package", {}) or {})
            send_pieces = set(str(p) for p in ((pkg.get("send_options") or {}).get("pieces") or ()) if str(p))
            cand_rows = [
                row for row in (pkg.get("parts") or ())
                if not send_pieces or str(row.get("piece") or "") in send_pieces or str(row.get("piece_stem") or "") in send_pieces
            ]
            piece_paths = list(
                dict.fromkeys(
                    str(row.get("piece_source_path") or "").strip()
                    for row in cand_rows
                    if str(row.get("piece_source_path") or "").strip()
                )
            )
            if len(piece_paths) == 1 and _HUB.hub is not None:
                single_path = piece_paths[0]
                single_pkg = {
                    **pkg,
                    "source_path": single_path,
                    "source": _Path(single_path).name,
                    "parts": [
                        {**row, "source_part_index": row.get("piece_part_index", local)}
                        for local, row in enumerate(cand_rows)
                    ],
                }
                single_event = {
                    "seq": int(staged.seq),
                    "source_path": single_path,
                    "staged": staged,
                    "package": single_pkg,
                    "reply_link": controller.link,
                    "on_result": lambda _seq, outcome, reasons=(): controller.complete_replacement(
                        applied=(outcome == "applied"),
                        reason="; ".join(str(r) for r in reasons if str(r)),
                    ),
                }
                tab.status_message_requested.emit(
                    f"Blender Bridge: Opening {_Path(single_path).stem} on its own for Import Replacement...",
                    False,
                )
                _hand_to_mesh_editor(single_event)
                raise ValueError(
                    f"Opened {_Path(single_path).stem} on its own for Import Replacement."
                )
            controller.complete_replacement(
                applied=False,
                reason="Import Replacement applies to one piece at a time.",
            )
            raise ValueError(
                "Choose one piece in Send options or Browse Archives, then send it again for Import Replacement."
            )
        from cdmw.services.blender_bridge.topology import source_targets

        # Scope the file override to this session. A second document opening its
        # picker must never consume the first document's staged file.
        args["_bridge_seq"] = staged.seq
        rows = controller.link.package.get("parts", ())
        keys = source_targets(session, rows)
        if keys:
            args.update(scope="selected", part_ids=list(dict.fromkeys(keys)))
        elif not args.get("scope"):
            args["scope"] = "entire"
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
    if command in {"undo", "redo", "blender_bridge_apply", "replacement_apply"}:
        _publish_texture_batch(tab, session)
    controller = getattr(session, "blender_bridge", None)
    if controller is None:
        return
    if command in {"replacement_apply", "replacement_cancel"} and getattr(controller, "handoff_seq", None) is not None:
        controller.complete_replacement(applied=command == "replacement_apply")
    elif command == "replacement_choose" and getattr(controller, "handoff_seq", None) is not None:
        pass
    elif not command.startswith("blender_bridge_"):
        return
    # Apply (or a Fast Apply inside Review) leaves its UI-thread work on the controller.
    pending = controller.take_after_apply() if hasattr(controller, "take_after_apply") else None
    if pending:
        for warn_text in pending.get("texture_warnings") or ():
            tab.status_message_requested.emit(f"Blender Bridge: {warn_text}", False)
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


def iter_shutdown_workers(tab) -> tuple[tuple[str, QThread | None, object | None], ...]:
    flow = getattr(tab, _STATE_ATTR, None)
    if flow is None or (flow.thread is None and flow.worker is None):
        return ()
    return (("blender_bridge", flow.thread, flow.worker),)


def shutdown(tab) -> None:
    """Tab or helper closing: stop polling and tell Blender the link is closing. Blender keeps running."""

    from shiboken6 import isValid

    if _HUB.tab is tab:
        _HUB.tab = None
    flow = getattr(tab, _STATE_ATTR, None)
    if flow is None:
        return
    controller = flow.controller
    timer = getattr(flow, "texture_timer", None)
    flow.texture_timer = None
    pending = getattr(flow, "texture_pending", None)
    if isinstance(pending, dict):
        pending.clear()
    else:
        flow.texture_pending = {}
    if timer is not None and isValid(timer):
        try:
            timer.stop()
        except RuntimeError:
            pass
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
        self.archive_request = 0
        self.archive_lock = threading.Lock()
        self.bodies = None
        self.catalog = None
        self.name_resolver = None
        self.hub = None
        self.worker = None
        self.thread = None
        self.receiver = None
        self.window = None
        self.tab = None
        self.connected_warmup_ids: set[int] = set()
        self.pending_mesh_handoff: dict[str, dict[str, Any]] = {}
        self.handoff_lookup = None
        self.handoff_dependencies = None
        self.handoff_request_seq = 0
        self.about_to_quit_connected = False
        self.shutting_down = False

    def cancel_pending_handoff_prep(self) -> None:
        self.handoff_request_seq += 1
        lookup, self.handoff_lookup = self.handoff_lookup, None
        if lookup is not None:
            cancel_fn = getattr(lookup, "cancel", None)
            if callable(cancel_fn):
                try:
                    cancel_fn()
                except Exception:  # noqa: BLE001
                    pass
        deps, self.handoff_dependencies = self.handoff_dependencies, None
        if deps is not None:
            cancel_fn = getattr(deps, "cancel", None)
            if callable(cancel_fn):
                try:
                    cancel_fn(clear_snapshot=True)
                except Exception:  # noqa: BLE001
                    pass
            delete_fn = getattr(deps, "deleteLater", None)
            if callable(delete_fn):
                try:
                    delete_fn()
                except RuntimeError:
                    pass

    def iter_shutdown_workers(self) -> tuple[tuple[str, QThread | None, object | None], ...]:
        if self.thread is None and self.worker is None:
            return ()
        return (("blender_bridge_hub", self.thread, self.worker),)

    def request_shutdown(self) -> None:
        self.shutting_down = True
        self.tab = None
        self.pending_mesh_handoff.clear()
        self.cancel_pending_handoff_prep()
        if self.worker is not None:
            self.worker.stop()
        if self.hub is not None:
            try:
                self.hub.close()
            except OSError:
                pass
        if self.thread is not None and self.thread is not QThread.currentThread():
            try:
                self.thread.requestInterruption()
                self.thread.quit()
            except RuntimeError:
                pass


_HUB = _Hub()


class _HubReceiver(QObject):
    mesh_handoff_ready = Signal(object, object, object)
    archive_loaded = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.mesh_handoff_ready.connect(self._on_mesh_handoff_ready)
        self.archive_loaded.connect(self._publish_archive)

    @Slot(object)
    def _publish_archive(self, publish):
        publish()

    @Slot(int, object)
    def changed(self, _generation, payload) -> None:
        if _HUB.shutting_down:
            return
        for event in payload.get("events", ()):
            kind = event.get("kind")
            if kind == "new_item_ready":
                _hand_to_new_item(event)
            elif kind == "hub_mesh_return_ready":
                _hand_to_mesh_editor(event)
            elif kind == "hub_animation_return_ready":
                _hand_to_clip_editor(event)
            elif kind == "live_preview_requested" and _HUB.hub is not None:
                try:
                    problem = str(_hub_live_preview() or "")
                except Exception as exc:  # noqa: BLE001
                    problem = str(exc)
                _HUB.hub.complete_live_preview(int(event.get("request_id", 0)), problem)
            elif kind == "config_failed":
                _emit_hub_status(f"Blender Bridge: {event['text']}", is_error=True)
            elif kind in {"rig_refused", "refused", "addon_version_mismatch"} and _HUB.tab is not None:
                msg_text = str(event.get("text", "") or "")
                prefix = "" if kind == "addon_version_mismatch" else "Blender Bridge: "
                _HUB.tab.status_message_requested.emit(f"{prefix}{msg_text}", kind != "addon_version_mismatch")

    @Slot(int, str)
    def failed(self, _generation, text) -> None:
        if _HUB.shutting_down:
            return
        if _HUB.tab is not None:
            _HUB.tab.status_message_requested.emit(f"Blender Bridge hub stopped: {text}", True)

    @Slot(object, object, object)
    def _on_mesh_handoff_ready(self, tab, state, text) -> None:
        if _HUB.shutting_down:
            return
        from shiboken6 import isValid

        if tab is not None and isinstance(tab, QObject) and not isValid(tab):
            return
        if tab is not None and isinstance(state, Mapping):
            expected_id = str(state.get("link_id") or "")
            session = getattr(tab, "standalone_rust_authoring_session", None)
            ctrl = getattr(session, "blender_bridge", None)
            ctrl_id = str(getattr(getattr(ctrl, "link", None), "link_id", "") or "")
            if expected_id and expected_id != ctrl_id:
                return
            push_state(tab, state)
        if text:
            status_text = str(text)
            is_error = state is None
            set_rust_status = getattr(tab, "_set_rust_status", None) if tab is not None else None
            if callable(set_rust_status):
                try:
                    set_rust_status(status_text, error=is_error)
                except TypeError:
                    set_rust_status(status_text)
            else:
                _emit_hub_status(status_text, is_error=is_error)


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
    merged: dict[str, str] = {}
    warmup = getattr(archive, "archive_item_finder_warmup_controller", None)
    snapshot = getattr(warmup, "item_display_names_snapshot", None)
    if callable(snapshot):
        try:
            snap = snapshot()
            if isinstance(snap, Mapping):
                merged.update({str(k): str(v) for k, v in snap.items() if v})
        except Exception:  # noqa: BLE001
            pass
    names = getattr(archive, "archive_item_display_names", None)
    if isinstance(names, Mapping):
        for _attempt in range(2):
            try:
                copied = dict(names)
                merged.update({str(k): str(v) for k, v in copied.items() if v})
                break
            except RuntimeError:
                continue
    return merged


def refresh_hub_item_names() -> None:
    if _HUB.name_resolver is not None:
        _HUB.name_resolver.invalidate()
    from cdmw.services.blender_bridge.item_names import invalidate_workspace_resolvers

    invalidate_workspace_resolvers()
    if _HUB.hub is not None:
        if _HUB.thread is not None and _HUB.thread.isRunning() and callable(getattr(_HUB.hub, "mark_archives_changed", None)):
            _HUB.hub.mark_archives_changed()
        else:
            _HUB.hub.notify_archives_changed()


def _connect_window_item_names_signal(window) -> None:
    main = _unwrap_main_window(window)
    archive = getattr(main, "archive", None)
    warmup = getattr(archive, "archive_item_finder_warmup_controller", None)
    signal = getattr(warmup, "itemNamesReady", None)
    if signal is not None and id(warmup) not in _HUB.connected_warmup_ids:
        try:
            signal.connect(lambda _sid="": refresh_hub_item_names())
            _HUB.connected_warmup_ids.add(id(warmup))
        except Exception:  # noqa: BLE001
            pass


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
        try:
            # Everything the archives send to Blender is in the bind pose, so this is too.
            return session._source_coordinate_mesh(mesh), skeleton
        except ValueError as exc:
            return f"The open mesh cannot be placed with the archive models: {exc}"

    return resolve


def _on_hub_config_update(body: Mapping[str, Any]) -> None:
    import os
    from pathlib import Path

    from cdmw.core import protected_roots

    hub = _HUB.hub
    if hub is None:
        return
    new_game = str(body.get("game_root") or "").strip()
    new_dmm = str(body.get("dmm_mods_root") or "").strip()
    if new_dmm:
        hub.dmm_mods_root = new_dmm
        hub.notify_archives_changed()
    if not new_game:
        return
    with _HUB.archive_lock:
        _HUB.archive_request += 1
        request = _HUB.archive_request
        bodies = _HUB.bodies
        previous = str(getattr(hub, "game_root", "") or "")
    if not Path(new_game).is_dir():
        raise ValueError(f"Game folder not found: {new_game}")
    if os.path.normcase(new_game) == os.path.normcase(previous):
        return
    protected_roots.add_game_root(Path(new_game))
    receiver = _HUB.receiver

    def publish(source=None, reader=None, problem=""):
        with _HUB.archive_lock:
            if (_HUB.shutting_down or _HUB.hub is not hub or _HUB.bodies is not bodies
                    or request != _HUB.archive_request):
                return
            if not problem:
                if bodies is not None:
                    bodies.set_source(source, read_entry=reader)
                hub.game_root = new_game
                if getattr(hub, "preview_renderer", None) is not None:
                    hub.preview_renderer.game_root = new_game
                if _HUB.name_resolver is not None:
                    _HUB.name_resolver.game_root = new_game
                    _HUB.name_resolver.invalidate()
        if problem:
            _emit_hub_status(f"Blender Bridge could not load {new_game}. {problem}", is_error=True)
            return
        if receiver is not None and callable(getattr(hub, "mark_archives_changed", None)):
            hub.mark_archives_changed()
        else:
            hub.notify_archives_changed()
        if receiver is not None:
            _emit_hub_status(f"Blender Bridge loaded archives from {new_game}.")

    def reload_archives():
        from functools import partial
        from cdmw.services.blender_bridge import daemon

        try:
            index, reader = daemon._default_archive_loader(Path(new_game))
            if not index:
                raise ValueError("The folder contains no archive entries.")
            done = partial(publish, daemon._StaticArchiveSource(index, reader), reader)
        except Exception as exc:
            done = partial(publish, problem=str(exc) or type(exc).__name__)
        if receiver is None:
            done()
        else:
            try:
                receiver.archive_loaded.emit(done)
            except RuntimeError:
                pass  # The window closed during the scan.

    if bodies is None:
        publish()
    else:
        threading.Thread(target=reload_archives, name="blender-bridge-archive-reload", daemon=True).start()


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
    from cdmw.services.blender_bridge.daemon import read_saved_paths
    from cdmw.services.blender_bridge.exporter import BlenderDirectExporter
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub
    from cdmw.services.blender_bridge.item_names import ItemDisplayNameResolver
    from cdmw.services.blender_bridge.link import bridge_roots, default_workspace
    from cdmw.services.blender_bridge.preview import BlenderBridgePreviewRenderer
    from cdmw.ui.shell.close_controller import register_transient_worker_controller
    from cdmw.workers.blender_bridge_workers import BlenderBridgePollWorker
    from cdmw.workers.thread_lifetime import release_worker_after_thread

    ws = workspace or getattr(main, "blender_bridge_workspace", None) or default_workspace()
    _HUB.shutting_down = False
    _HUB.window = main
    _HUB.bodies = ArchiveBodies(_archive_source_from_window(main), dmm_library=_dmm_library)
    cfg_game, cfg_dmm = read_saved_paths()
    src_root = str(getattr(_HUB.bodies.source, "package_root", "") or "")
    resolved_game = src_root or (str(cfg_game) if cfg_game else "")
    _HUB.name_resolver = ItemDisplayNameResolver(
        ws,
        extra_names=lambda: _display_names_from_window(_HUB.window),
        game_root=resolved_game,
    )
    _HUB.catalog = ArchiveMeshCatalog(_HUB.bodies, name_resolver=_HUB.name_resolver)
    _connect_window_item_names_signal(main)
    _bridge_pub, bridge_priv = bridge_roots(ws)
    preview_renderer = BlenderBridgePreviewRenderer(
        _HUB.bodies,
        _HUB.catalog,
        bridge_priv / "preview_cache",
        game_root=resolved_game,
    )
    _HUB.hub = BlenderBridgeHub(
        ws,
        resolve_body=open_asset_resolver(None, _HUB.bodies),
        list_targets=_HUB.bodies.targets,
        catalog=_HUB.catalog,
        exporter=BlenderDirectExporter(),
        preview_renderer=preview_renderer,
        game_root=resolved_game,
        dmm_mods_root=str(cfg_dmm) if cfg_dmm else "",
        on_config_update=_on_hub_config_update,
        defer_live_preview=True,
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
    if main is not None:
        register_transient_worker_controller(main, _HUB)
    app = QCoreApplication.instance()
    if app is not None and not _HUB.about_to_quit_connected:
        app.aboutToQuit.connect(stop_hub)
        _HUB.about_to_quit_connected = True
    thread.start(QThread.LowPriority)
    return _HUB.hub


def _hub_live_preview() -> str:
    from cdmw.services.blender_bridge.live_link import preview_in_live_edit

    return preview_in_live_edit(None)


def refresh_hub_archive_source(window=None) -> None:
    """Update the running hub when the main window finishes loading or changing archives."""

    if _HUB.hub is None or _HUB.bodies is None:
        return
    main = _unwrap_main_window(window or _HUB.window)
    if main is None:
        return
    _HUB.window = main
    _connect_window_item_names_signal(main)
    source = _archive_source_from_window(main)
    if _HUB.bodies.source != source:
        with _HUB.archive_lock:
            _HUB.archive_request += 1
            _HUB.bodies.set_source(source)
        resolved_game = str(getattr(source, "package_root", "") or _HUB.hub.game_root or "")
        _HUB.hub.game_root = resolved_game
        if _HUB.name_resolver is not None:
            _HUB.name_resolver.game_root = resolved_game
            _HUB.name_resolver.invalidate()
        if getattr(_HUB.hub, "preview_renderer", None) is not None:
            _HUB.hub.preview_renderer.game_root = resolved_game
        if _HUB.thread is not None and _HUB.thread.isRunning() and callable(getattr(_HUB.hub, "mark_archives_changed", None)):
            _HUB.hub.mark_archives_changed()
        else:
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
    from cdmw.services.blender_bridge.daemon import read_saved_paths
    from cdmw.services.blender_bridge.exporter import BlenderDirectExporter
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub
    from cdmw.services.blender_bridge.item_names import ItemDisplayNameResolver
    from cdmw.services.blender_bridge.link import bridge_roots
    from cdmw.services.blender_bridge.preview import BlenderBridgePreviewRenderer
    from cdmw.ui.shell.close_controller import register_transient_worker_controller
    from cdmw.workers.blender_bridge_workers import BlenderBridgePollWorker
    from cdmw.workers.thread_lifetime import release_worker_after_thread

    _HUB.shutting_down = False
    _HUB.tab = tab
    if hasattr(tab, "window"):
        _HUB.window = _unwrap_main_window(tab.window())
    _HUB.bodies = ArchiveBodies(archive_source_for(tab), dmm_library=_dmm_library)
    cfg_game, cfg_dmm = read_saved_paths()
    src_root = str(getattr(_HUB.bodies.source, "package_root", "") or "")
    ws = workspace_for(tab)
    resolved_game = src_root or (str(cfg_game) if cfg_game else "")
    _HUB.name_resolver = ItemDisplayNameResolver(
        ws,
        extra_names=lambda: _display_names_from_window(_HUB.window),
        game_root=resolved_game,
    )
    _HUB.catalog = ArchiveMeshCatalog(_HUB.bodies, name_resolver=_HUB.name_resolver)
    _connect_window_item_names_signal(_HUB.window)
    _bridge_pub, bridge_priv = bridge_roots(ws)
    preview_renderer = BlenderBridgePreviewRenderer(
        _HUB.bodies,
        _HUB.catalog,
        bridge_priv / "preview_cache",
        game_root=resolved_game,
    )
    _HUB.hub = BlenderBridgeHub(
        ws,
        resolve_body=open_asset_resolver(tab, _HUB.bodies),
        list_targets=_HUB.bodies.targets,
        catalog=_HUB.catalog,
        exporter=BlenderDirectExporter(),
        preview_renderer=preview_renderer,
        game_root=resolved_game,
        dmm_mods_root=str(cfg_dmm) if cfg_dmm else "",
        on_config_update=_on_hub_config_update,
        defer_live_preview=True,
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
    if _HUB.window is not None:
        register_transient_worker_controller(_HUB.window, _HUB)
    app = QCoreApplication.instance()
    if app is not None and not _HUB.about_to_quit_connected:
        app.aboutToQuit.connect(stop_hub)
        _HUB.about_to_quit_connected = True
    thread.start(QThread.LowPriority)
    return _HUB.hub


def stop_hub() -> None:
    _HUB.shutting_down = True
    worker, thread, hub, receiver = _HUB.worker, _HUB.thread, _HUB.hub, _HUB.receiver
    _HUB.worker = _HUB.thread = _HUB.hub = _HUB.catalog = _HUB.name_resolver = _HUB.bodies = _HUB.receiver = None
    _HUB.tab = None
    _HUB.connected_warmup_ids.clear()
    _HUB.pending_mesh_handoff.clear()
    _HUB.cancel_pending_handoff_prep()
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
            thread.requestInterruption()
            thread.quit()
        except RuntimeError:
            pass


def _start_new_item_import(page, path) -> str:
    from pathlib import Path as _Path

    controller = getattr(page, "controller", None)
    if getattr(controller, "busy", False):
        return "Create New Item is busy; send the model again when it finishes."
    model_path = _Path(path)
    draft = getattr(controller, "draft", None)
    if draft is not None and getattr(draft, "template_key", None) is None:
        open_source = getattr(page, "open_model_source", None)
        if callable(open_source):
            open_source(model_path)
        return "Choose a template first."
    steps = getattr(page, "steps", None)
    if steps is not None and hasattr(steps, "setCurrentRow"):
        steps.setCurrentRow(2)
    panel = page.model_panel
    index = panel.import_skin_policy.findData("preserve")
    if index >= 0:
        panel.import_skin_policy.setCurrentIndex(index)
    panel.import_model.setChecked(True)
    panel._start_import(model_path, panel.import_skin_policy.currentData())
    return ""


def send_to_create_new_item(window, path, *, on_complete=None) -> str:
    """Open Blender's model in Create New Item with Keep Imported Weights; auto-opens the tab if closed."""

    from PySide6.QtCore import QTimer

    from cdmw.ui.shell.lazy_tool_tab import created_tool_widget

    shell = getattr(window, "shell", None) or window
    tab = getattr(shell, "new_item_studio_tab", None)
    if tab is None:
        return "Open Create New Item first, then send the model from Blender again."
    raw_page = created_tool_widget(tab)
    page = getattr(raw_page, "workflow", raw_page) if raw_page is not None else None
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
        target_widget = getattr(widget, "workflow", widget)
        if getattr(target_widget, "_panels_built", False):
            problem = _start_new_item_import(target_widget, path)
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
    elif raw_page is not None:
        _finish_when_panels_ready(raw_page)
    else:
        return "Open Create New Item first, then send the model from Blender again."
    return ""


def _hand_to_new_item(event) -> None:
    import inspect

    hub, tab, window = _HUB.hub, _HUB.tab, _HUB.window
    if hub is None:
        return
    target_window = window or (tab.window() if tab is not None and hasattr(tab, "window") else None)
    if target_window is None:
        hub.complete_new_item(accepted=False, reason="CDMW's window is closed.")
        _emit_hub_status("CDMW's window is closed.", is_error=True)
        return

    completed = False

    def done(accepted: bool, reason: str) -> None:
        nonlocal completed
        if completed:
            return
        completed = True
        if _HUB.hub is not None:
            _HUB.hub.complete_new_item(accepted=accepted, reason=reason)
        _emit_hub_status(reason or "Opened Blender's model in Create New Item.", is_error=not accepted)

    params = inspect.signature(send_to_create_new_item).parameters
    accepts_callback = "on_complete" in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    )
    if accepts_callback:
        problem = send_to_create_new_item(target_window, event["path"], on_complete=done)
        if problem and not completed:
            done(False, problem)
    else:
        problem = send_to_create_new_item(target_window, event["path"])
        done(not problem, problem)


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


def _tab_local_mesh_path(candidate) -> str:
    from pathlib import Path as _Path

    finder = getattr(candidate, "_current_target_entry", None)
    target = finder() if callable(finder) else getattr(candidate, "current_archive_selection", None)
    prepared = getattr(target, "prepared_path", None)
    if prepared:
        try:
            return str(_Path(prepared).resolve()).replace("\\", "/").casefold()
        except OSError:
            return str(prepared).replace("\\", "/").casefold()
    raw = str(getattr(candidate, "standalone_current_path", "") or getattr(target, "path", "") or "")
    return raw.replace("\\", "/").strip("/").casefold()


def _deliver_hub_return_to_tab(tab, event: Mapping[str, Any]) -> None:
    """Attach a staged Hub return to a ready Mesh Editor tab off the UI thread."""

    import threading

    from shiboken6 import isValid

    from cdmw.services.blender_bridge.controller import BlenderBridgeController

    doc_tab = tab
    if isinstance(doc_tab, QObject) and not isValid(doc_tab):
        return
    session = getattr(doc_tab, "standalone_rust_authoring_session", None)
    hub = _HUB.hub
    if session is None or hub is None:
        return
    controller = getattr(session, "blender_bridge", None)
    if controller is None:
        controller = BlenderBridgeController(workspace_for(doc_tab))
        session.blender_bridge = controller
    staged = event["staged"]
    package = event["package"]
    seq = int(event["seq"])
    reply_link = event.get("reply_link") or hub.link
    result_cb = event.get("on_result") or hub.complete_mesh_return

    def work():
        if isinstance(doc_tab, QObject) and not isValid(doc_tab):
            result_cb(seq, outcome="refused", reasons=["Mesh Editor tab closed before handoff."])
            return
        if getattr(doc_tab, "standalone_rust_authoring_session", None) is not session:
            result_cb(seq, outcome="refused", reasons=["Mesh Editor tab changed before handoff."])
            return
        try:
            state = controller.adopt_hub_return(
                session,
                staged,
                package,
                hub_link=reply_link,
                on_result=result_cb,
            )
        except Exception as exc:  # noqa: BLE001
            result_cb(seq, outcome="refused", reasons=[str(exc)])
            receiver = _HUB.receiver
            if receiver is not None and not _HUB.shutting_down:
                try:
                    if not isinstance(receiver, QObject) or isValid(receiver):
                        receiver.mesh_handoff_ready.emit(doc_tab, None, f"Blender Bridge: {exc}")
                except RuntimeError:
                    pass
            return
        receiver = _HUB.receiver
        if receiver is not None and not _HUB.shutting_down:
            try:
                if not isinstance(receiver, QObject) or isValid(receiver):
                    receiver.mesh_handoff_ready.emit(
                        doc_tab,
                        state,
                        "Blender sent edits — review and Apply in Mesh Editor > Output > Blender Bridge.",
                    )
            except RuntimeError:
                pass

    threading.Thread(target=work, name="blender-bridge-handoff", daemon=True).start()


def _hand_to_mesh_editor(event: Mapping[str, Any]) -> None:
    from pathlib import Path as _Path

    hub, window, tab = _HUB.hub, _HUB.window, _HUB.tab
    if hub is None:
        return
    seq = int(event["seq"])
    source_path = str(event.get("source_path") or "")
    norm = source_path.replace("\\", "/").strip("/").lower()
    local_norm = ""
    if source_path and _Path(source_path).is_file():
        try:
            local_norm = str(_Path(source_path).resolve()).replace("\\", "/").casefold()
        except OSError:
            local_norm = norm
    target_window = _unwrap_main_window(window or (tab.window() if tab is not None and hasattr(tab, "window") else None))
    if target_window is None:
        hub.complete_mesh_return(seq, outcome="refused", reasons=["CDMW's window is closed."])
        return
    _present_window(target_window)

    # Check all open Mesh Editor tabs for a ready session editing this exact archive or local mesh.
    from cdmw.services.mesh_asset_context import is_item_set
    from cdmw.ui.shell.lazy_tool_tab import created_tool_widget

    shell = getattr(target_window, "shell", None) or target_window
    editor_container = getattr(shell, "mesh_editor_tab", None)
    mesh_view = getattr(shell, "_mesh_documents", lambda: None)()
    candidates = list(getattr(mesh_view, "documents", ()) or ())
    editor_root = created_tool_widget(editor_container) if editor_container is not None else tab
    if editor_root is not None and editor_root not in candidates:
        candidates.append(editor_root)
    for candidate in candidates:
        cand_entry = getattr(candidate, "current_archive_selection", None)
        cand_norm = str(getattr(cand_entry, "path", "") or "").replace("\\", "/").strip("/").lower()
        cand_local = _tab_local_mesh_path(candidate) if local_norm else ""
        matched_target = (cand_norm == norm) or bool(local_norm and cand_local == local_norm)
        cand_session = getattr(candidate, "standalone_rust_authoring_session", None)
        cand_is_item_set = bool(getattr(candidate, "edit_item_set", False))
        if not cand_is_item_set and cand_session is not None:
            shadow_service = getattr(cand_session, "shadow_service", None)
            shadow_id = getattr(cand_session, "shadow_session_id", None)
            if shadow_service is not None and shadow_id:
                try:
                    cand_is_item_set = is_item_set(
                        getattr(shadow_service._session(shadow_id), "archive_refit_context", None)
                    )
                except Exception:  # noqa: BLE001
                    cand_is_item_set = False
        if (
            not cand_is_item_set
            and getattr(candidate, "standalone_rust_ready", False)
            and cand_session is not None
            and matched_target
        ):
            if mesh_view is not None and hasattr(mesh_view, "index_of") and hasattr(mesh_view, "set_active"):
                idx = mesh_view.index_of(candidate)
                if idx >= 0:
                    mesh_view.set_active(idx)
            activate = getattr(shell, "_activate_tool_widget", None)
            if callable(activate) and editor_container is not None:
                activate(editor_container)
            _HUB.tab = candidate
            _deliver_hub_return_to_tab(candidate, event)
            return

    def _on_open_fail(pending_key: str, msg: str | None = None) -> None:
        _HUB.pending_mesh_handoff.pop(pending_key, None)
        reason = str(msg or "").strip()
        result_cb = event.get("on_result") or hub.complete_mesh_return
        result_cb(
            seq,
            outcome="refused",
            reasons=[reason or "Could not open that mesh in Mesh Editor; open it in CDMW first."],
        )
        if reason:
            _emit_hub_status(f"Blender Bridge: {reason}", is_error=True)
        else:
            _emit_hub_status("Blender Bridge: could not open that mesh in Mesh Editor.", is_error=True)

    archive = getattr(shell, "archive", None)
    remote_bridge = getattr(archive, "archive_remote_bridge", None)
    catalogue_service = getattr(archive, "archive_catalogue_service", None)
    if (
        norm
        and not local_norm
        and bool(getattr(remote_bridge, "displays_v2", False))
        and getattr(catalogue_service, "current_session", None) is not None
    ):
        _open_archive_entry_for_hub_return(
            shell,
            archive,
            catalogue_service,
            norm,
            event,
            on_fail=lambda msg=None: _on_open_fail(norm, msg),
        )
        return

    entry = _HUB.bodies.entry(norm) if _HUB.bodies is not None else None
    launcher_fn = getattr(shell, "_launch_archive_mesh_editor_for_entry", None)
    if entry is not None and callable(launcher_fn):
        _HUB.pending_mesh_handoff[norm] = dict(event)
        try:
            launched = launcher_fn(entry)
        except Exception as exc:  # noqa: BLE001
            _HUB.pending_mesh_handoff.pop(norm, None)
            hub.complete_mesh_return(seq, outcome="refused", reasons=[str(exc)])
            _emit_hub_status(f"Blender Bridge: {exc}", is_error=True)
            return
        if launched is False:
            _HUB.pending_mesh_handoff.pop(norm, None)
            hub.complete_mesh_return(seq, outcome="refused",
                                     reasons=["Could not open that mesh in Mesh Editor; open it in CDMW first."])
            _emit_hub_status("Blender Bridge: could not open that mesh in Mesh Editor.", is_error=True)
        return
    if local_norm:
        from cdmw.ui.mesh_editor.local_mesh_open import open_local_mesh_file

        _HUB.pending_mesh_handoff[local_norm] = dict(event)
        _on_local_fail = lambda msg=None: _on_open_fail(local_norm, msg)  # noqa: E731

        try:
            launched_local = open_local_mesh_file(
                shell,
                _Path(source_path),
                on_error=_on_local_fail,
                on_cancelled=_on_local_fail,
            )
        except Exception as exc:  # noqa: BLE001
            _on_local_fail(str(exc))
            return
        if launched_local is False:
            _on_local_fail()
        return
    hub.complete_mesh_return(seq, outcome="refused",
                             reasons=["Could not open that mesh in Mesh Editor; open it in CDMW first."])
    _emit_hub_status("Blender Bridge: could not open that mesh in Mesh Editor.", is_error=True)


def _open_archive_entry_for_hub_return(
    shell,
    archive,
    catalogue_service,
    norm: str,
    event: Mapping[str, Any],
    *,
    on_fail: Callable[[str | None], None],
) -> None:
    """Resolve and open a single archive mesh cleanly in v2 Archive Browser without dragging in Item Sets."""

    from cdmw.domain.archives.catalogue import ArchiveLookupKind
    from cdmw.ui.archive_browser.remote_entry_lookup import lookup_requests, start_live_catalogue_lookup
    from cdmw.ui.archive_browser.remote_preview_dependencies import ArchiveRemotePreviewDependencyProvider
    from cdmw.ui.archive_browser.workflow_dependencies import ArchiveWorkflowDependencyContext

    hub = _HUB.hub
    if hub is None:
        return
    seq = int(event["seq"])
    session = getattr(catalogue_service, "current_session", None)
    if session is None:
        on_fail("Load the game archives in CDMW first.")
        return
    blocked_fn = getattr(shell, "_mesh_editor_open_blocked", None)
    if callable(blocked_fn) and blocked_fn():
        hub.complete_mesh_return(seq, outcome="refused", reasons=["Mesh Editor preflight failed."])
        return

    _HUB.cancel_pending_handoff_prep()
    prep_seq = _HUB.handoff_request_seq
    _HUB.pending_mesh_handoff[norm] = dict(event)

    def _fail(msg: str | None = None) -> None:
        if prep_seq != _HUB.handoff_request_seq or _HUB.shutting_down:
            return
        _HUB.cancel_pending_handoff_prep()
        on_fail(msg)

    def _on_lookup_done(outcome) -> None:
        if prep_seq != _HUB.handoff_request_seq or _HUB.shutting_down:
            return
        _HUB.handoff_lookup = None
        matches = [
            dto for dto in getattr(outcome, "entries", ())
            if str(getattr(dto, "path", "") or "").replace("\\", "/").strip("/").lower() == norm
        ]
        if not matches:
            _fail()
            return
        dto = next((m for m in matches if getattr(m, "is_active_override", False)), matches[0])
        provider = ArchiveRemotePreviewDependencyProvider(
            catalogue_service,
            parent=archive if isinstance(archive, QObject) else None,
        )
        _HUB.handoff_dependencies = provider

        def _cleanup_provider() -> None:
            if _HUB.handoff_dependencies is provider:
                _HUB.handoff_dependencies = None
            try:
                provider.deleteLater()
            except RuntimeError:
                pass

        def _on_ready(req_id: int, snapshot) -> None:
            if int(req_id) != prep_seq or prep_seq != _HUB.handoff_request_seq or _HUB.shutting_down:
                _cleanup_provider()
                return
            _cleanup_provider()
            if (
                snapshot is None
                or getattr(snapshot, "truncated", False)
                or any(getattr(c, "prepared_path", None) is None for c in getattr(snapshot, "entries", ()))
            ):
                _fail()
                return
            current_session = getattr(catalogue_service, "current_session", None)
            same_session = getattr(current_session, "session_id", None) == snapshot.session_id
            context = ArchiveWorkflowDependencyContext(
                selected_entry=snapshot.selected_entry,
                entries=snapshot.entries,
                entries_by_normalized_path=snapshot.entries_by_normalized_path,
                entries_by_basename=snapshot.entries_by_basename,
                remote=True,
                archive_index_path=str(getattr(current_session, "index_path", "") or "") if same_session else "",
                archive_package_root=str(getattr(current_session, "package_root", "") or "") if same_session else "",
            )
            opener = getattr(shell, "_open_archive_mesh_editor_with_dependencies", None)
            if not callable(opener):
                _fail()
                return
            mesh_view = getattr(shell, "_mesh_documents", lambda: None)()
            editor_container = getattr(shell, "mesh_editor_tab", None)
            active_before = getattr(mesh_view, "active", None) if mesh_view is not None else editor_container
            req_before = getattr(active_before, "archive_session_load_request_id", None)
            try:
                opener(context.selected_entry, context)
            except Exception as exc:  # noqa: BLE001
                _fail(str(exc))
                return
            active_after = getattr(mesh_view, "active", None) if mesh_view is not None else editor_container
            if (
                norm in _HUB.pending_mesh_handoff
                and active_after is active_before
                and active_after is not None
                and hasattr(active_after, "archive_session_load_request_id")
                and getattr(active_after, "archive_session_load_request_id", None) == req_before
                and not getattr(active_after, "_queued_archive_session_open", None)
            ):
                _fail()

        def _on_failed(req_id: int, message: str) -> None:
            if int(req_id) != prep_seq:
                return
            _cleanup_provider()
            _fail(str(message or ""))

        provider.ready.connect(_on_ready)
        provider.failed.connect(_on_failed)
        if not provider.request(dto, ui_request_id=prep_seq):
            _cleanup_provider()
            _fail()

    def _on_lookup_error(message: str) -> None:
        _HUB.handoff_lookup = None
        _fail(str(message or ""))

    lookup = start_live_catalogue_lookup(
        archive,
        "_hub_mesh_handoff_lookup",
        lookup_requests(session.session_id, ArchiveLookupKind.EXACT_PATHS, (norm,)),
        on_done=_on_lookup_done,
        on_error=_on_lookup_error,
    )
    _HUB.handoff_lookup = lookup
    if lookup is None:
        _fail()


def deliver_pending_hub_return_on_ready(tab) -> bool:
    """When Mesh Editor finishes opening a mesh launched by a Hub return, attach its review."""

    if not _HUB.pending_mesh_handoff or _HUB.hub is None:
        return False
    entry = getattr(tab, "current_archive_selection", None)
    keys = []
    norm = str(getattr(entry, "path", "") or "").replace("\\", "/").strip("/").lower()
    if norm:
        keys.append(norm)
    local_norm = _tab_local_mesh_path(tab)
    if local_norm and local_norm not in keys:
        keys.append(local_norm)
    event = None
    for key in keys:
        event = _HUB.pending_mesh_handoff.pop(key, None)
        if event is not None:
            break
    if event is None:
        return False
    _HUB.tab = tab
    _deliver_hub_return_to_tab(tab, event)
    return True


def _texture_context(tab):
    """Capture only immutable inputs for the command worker, including unsaved edits."""
    from dataclasses import replace
    from .live_texture_updates import image_rgba8
    from .textures_panel import made_from_several_files

    groups = {i: replace(g, rows=tuple(row for row in g.rows if not made_from_several_files(row)))
              for i, g in _texture_groups(tab).items()}
    live = tab._live_textures()
    # Keep implicitly shared snapshots here. The worker copies only the maps
    # this return actually changes, away from the UI thread.
    from functools import partial
    from PySide6.QtGui import QImage

    current = {sha: partial(image_rgba8, QImage(image)) for sha, image in live.edited_textures().items()}
    return tab._live_texture_session_id(), groups, current


def hold_texture_edits(tab):
    """Keep paint and the debounce timer from racing a captured texture batch."""
    from shiboken6 import isValid

    get_dock = getattr(tab, "_texture_tools_panel", None)
    dock = get_dock() if callable(get_dock) else None
    flow = _state(tab)
    timer = getattr(flow, "texture_timer", None)
    paused = timer is not None and isValid(timer) and timer.isActive()
    if paused:
        timer.stop()
    enabled = isinstance(dock, QObject) and isValid(dock) and dock.isEnabled()
    if enabled:
        dock.setEnabled(False)

    def release():
        if enabled and isValid(dock):
            dock.setEnabled(True)
        if paused and isValid(timer) and getattr(flow, "texture_pending", None) and not timer.isActive():
            timer.start(TEXTURE_PUSH_DELAY_MS)

    return release


def _publish_texture_batch(tab, session):
    """A committed mesh step drives live rendering, draft saving and any open dock."""
    import zlib
    import numpy as np
    from PySide6.QtGui import QImage

    if not getattr(session, "shadow_service", None):
        return
    shadow = session.shadow_service._session(session.shadow_session_id)
    with shadow.export_lock:
        pending, shadow.pending_bridge_textures = shadow.pending_bridge_textures, ()
    if not pending:
        return
    direction, batch = pending
    if batch[0].document != tab._live_texture_session_id():
        return
    live = tab._live_textures()
    tools = getattr(tab, "_texture_tools_panel", None)
    dock = tools() if callable(tools) else tools
    queued = getattr(_state(tab), "texture_pending", {})
    for edit in batch:
        # A local stroke made before Apply may still be waiting for its debounce
        # timer. It must not overwrite the accepted Blender image seconds later.
        queued.pop(edit.sha, None)
        size = edit.source.original
        data = zlib.decompress(edit.before if direction == "undo" else edit.after)
        image = QImage(data, size.width, size.height, size.width * 4, QImage.Format.Format_RGBA8888).copy()
        live.remember_source(edit.sha, edit.source)
        live.push(edit.sha, image, changed=direction != "undo" or edit.was_edited,
                  send_to_renderer=edit.in_renderer)
        if dock is not None:
            pixels = np.frombuffer(data, dtype=np.uint8).reshape(size.height, size.width, 4)
            dock.show_bridge_pixels(edit.document, edit.sha, pixels, direction, edit.change_id)
        if direction != "apply":
            forward_texture_edit(tab, edit.sha, image)
    tab._live_texture_keeper().edited()


def _texture_groups(tab):
    panel = getattr(tab, "_textures_panel", None)
    if callable(panel):
        panel = panel()
    return {group.part_index: group for group in getattr(panel, "groups", ())}


def _matches_texture_part(groups, part, name, role, source_sha256, users, *, target_part=None):
    """Match the texture loaded for this Part, even with repeated display names."""
    if target_part is not None and target_part != part:
        return False
    group = groups.get(part)
    if group is not None:
        hashes = {
            row.source_sha256.lower() for row in group.rows
            if row.source_sha256 and row.role.casefold() in ROLE_CHANNELS.get(role, ())
        }
        if hashes:
            return source_sha256.lower() in hashes
        # Older documents can lack hashes. The heading includes the source file,
        # but two identically named parts of the same file are still ambiguous.
        name = group.group_heading
        if target_part is None and any(g is not group and g.group_heading == name for g in groups.values()):
            return False
    if users:
        return name in users
    return target_part is not None


def apply_textures_to_dock(tab, textures) -> list[str]:
    """Put Blender's role PNGs into the open Texture Editor tabs; one Undo step each there.

    Returns what could not be placed and why. The open texture must match the
    document, Part and channel unambiguously.
    """

    import numpy as np
    from PIL import Image

    raw_dock = (
        getattr(tab, "_texture_tools_panel", None)
        or getattr(getattr(tab, "host", None), "_texture_tools_panel", None)
    )
    dock = (raw_dock() if callable(raw_dock) else raw_dock) or getattr(
        getattr(tab, "standalone_workspace", None), "texture_tools_dock", None
    )
    targets = list(getattr(dock, "_targets", {}).values()) if dock is not None else []
    document_id = getattr(tab, "_live_texture_session_id", None)
    if callable(document_id):
        current = document_id()
        targets = [target for target in targets if target.session_id == current]
    groups = _texture_groups(tab)
    problems = []
    from cdmw.ui.mesh_editor.shared_history_routing import texture_history_changed

    live = tab._live_textures() if callable(getattr(tab, "_live_textures", None)) else None
    keeper = tab._live_texture_keeper() if callable(getattr(tab, "_live_texture_keeper", None)) else None
    for row in textures:
        key_parts = str(row["key"]).rsplit(":", 2)
        role = key_parts[-1]
        part = row.get("source_part_index")
        if part is None and len(key_parts) == 3 and key_parts[1].isdigit():
            part = int(key_parts[1])
        if row.get("baked_preview_modified"):
            problems.append(
                f"{role}: painted over a baked layered preview; applying it overrides native layered dyeable shaders with a flat base texture."
            )
        matches = [t for t in targets if str(getattr(t, "channel", "")).lower() in ROLE_CHANNELS.get(role, set())]
        if part is not None and (groups or row.get("part_name") or "source_part_index" in row):
            matches = [
                target for target in matches
                if _matches_texture_part(
                    groups, part, row.get("part_name"), role, target.source_sha256,
                    getattr(target, "users", ()), target_part=getattr(target, "part_index", None),
                )
            ]
        if len(matches) != 1:
            problems.append(f"{role}: open {'that' if not matches else 'only one'} texture in the Texture Editor "
                            f"before applying a return. The skipped PNG is at {row['path']}.")
            continue
        try:
            with Image.open(row["path"]) as image:
                rgba = np.asarray(image.convert("RGBA"), dtype=np.uint8).copy()
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
            problems.append(f"{role}: could not read the returned texture ({exc}).")
            continue
        target = matches[0]
        if role == "roughness_metallic":
            from cdmw.services.blender_bridge.materials import material_from_gltf, material_layout
            from .live_texture_updates import image_rgba8

            try:
                layout = material_layout(row.get("part", {}))
                prior = live.edited_textures().get(target.source_sha256) if live else None
                if prior is not None:
                    w, h, data = image_rgba8(prior)
                    original = np.frombuffer(data, np.uint8).reshape(h, w, 4)
                else:
                    with Image.open(target.source_path) as source:
                        original = np.array(source.convert("RGBA"))
                rgba = material_from_gltf(rgba, original, layout)
            except (ValueError, OSError, AttributeError) as exc:
                problems.append(str(exc))
                continue
        if not dock.sync_external_texture_edit(target.session_id, target.source_sha256, rgba, label="Blender texture"):
            problems.append(f"{role}: the Texture Editor did not take it.")
            continue
        if live is not None:
            from PySide6.QtGui import QImage

            arr = np.ascontiguousarray(rgba, dtype=np.uint8)
            qimg = QImage(arr.data, arr.shape[1], arr.shape[0], arr.shape[1] * 4, QImage.Format.Format_RGBA8888).copy()
            live.push(target.source_sha256, qimg, send_to_renderer=True)
        if keeper is not None:
            keeper.edited()
        texture_history_changed(tab)
    return problems


CHANNEL_ROLES = {channel: role for role, channels in ROLE_CHANNELS.items() for channel in channels}
TEXTURE_PUSH_DELAY_MS = 750


def forward_texture_edit(tab, source_sha256: str, image) -> bool:
    """After a Texture Editor edit on a linked asset, send its pixels to Blender (debounced).

    The live DDS CDMW writes for its own viewport is uncompressed RGBA8 of these
    same pixels, so the role PNG is made from the edited image, not decoded back.
    """

    from PySide6.QtCore import QTimer
    from shiboken6 import isValid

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
    package = link.package
    groups = _texture_groups(tab)
    parts = []
    for row in package.get("parts", ()):
        if not _matches_texture_part(groups, row.get("source_part_index", row["part_index"]),
                                     row.get("name"), role, source_sha256, users):
            continue
        layout = None
        if role == "roughness_metallic":
            from cdmw.services.blender_bridge.materials import material_layout

            try:
                layout = material_layout(row)
            except ValueError as exc:
                if hasattr(tab, "status_message_requested"):
                    tab.status_message_requested.emit(str(exc), True)
                continue
        parts.append((str(row.get("asset_id", "asset")), int(row["part_index"]), layout))
    if not parts:
        return False
    flow = _state(tab)
    pending = getattr(flow, "texture_pending", None)
    if pending is None:
        flow.texture_pending = pending = {}
    timer = getattr(flow, "texture_timer", None)
    if timer is None or not isValid(timer):
        flow.texture_timer = timer = QTimer(tab if isinstance(tab, QObject) else None)
        timer.setSingleShot(True)
        timer.timeout.connect(lambda: _flush_textures(tab))
    pending[source_sha256] = (package, role, parts, image.copy())
    timer.start(TEXTURE_PUSH_DELAY_MS)
    return True


def _flush_textures(tab) -> None:
    import threading

    import numpy as np

    from cdmw.ui.mesh_editor.live_texture_updates import image_rgba8

    flow = _state(tab)
    pending, flow.texture_pending = dict(getattr(flow, "texture_pending", {}) or {}), {}
    session = getattr(tab, "standalone_rust_authoring_session", None)
    controller = getattr(session, "blender_bridge", None)
    link = getattr(controller, "link", None)
    if link is None or not pending:
        return
    package = link.package
    entries = []
    for original_package, role, parts, image in pending.values():
        if original_package is not package:
            continue
        width, height, data = image_rgba8(image)  # QImage work stays on the UI thread
        rgba = np.frombuffer(data, dtype=np.uint8).reshape(height, width, 4).copy()
        entries.extend({"role": role, "asset_id": asset, "part_index": part, "rgba": rgba, "layout": layout}
                       for asset, part, layout in parts)
    if not entries:
        return

    def send():
        try:
            from cdmw.services.blender_bridge.materials import material_to_gltf

            for entry in entries:
                if entry["layout"]:
                    entry["rgba"] = material_to_gltf(entry["rgba"], entry["layout"])
            controller.send_texture_update(entries, expected_package=package)
        except Exception:  # noqa: BLE001 - Blender closed in the meantime; the next edit retries
            pass

    threading.Thread(target=send, name="blender-bridge-textures", daemon=True).start()


__all__ = ["after_command", "forward_texture_edit", "apply_textures_to_dock", "deliver_pending_hub_return_on_ready",
           "ensure_hub", "ensure_hub_for_window", "open_asset_resolver", "refresh_hub_archive_source",
           "send_to_create_new_item", "stop_hub", "helper_supports_bridge", "prepare_blender_bridge_event",
           "push_state", "shutdown", "start_polling", "stop_polling", "workspace_for"]
