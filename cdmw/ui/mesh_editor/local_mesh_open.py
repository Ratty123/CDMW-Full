"""Async launch of loose local ``.pac``/``.pam``/``.pamlod`` files into Mesh Editor."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from types import MappingProxyType

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QFileDialog, QWidget

from cdmw.domain.archives.catalogue import ArchiveLookupKind
from cdmw.domain.archives.catalogue_operations import PrepareEntriesRequest, PrepareEntriesResult
from cdmw.services.local_mesh_source import LocalMeshPreparedSource, prepare_local_mesh_source
from cdmw.ui.archive_browser.remote_entry_lookup import lookup_requests, start_live_catalogue_lookup
from cdmw.ui.archive_browser.workflow_dependencies import ArchiveWorkflowDependencyContext

_GENERATION_ATTR = "_local_mesh_open_generation"
_STOP_SET_ATTR = "_local_mesh_open_stop_events"
_QUEUE_ATTR = "_local_mesh_open_queue"
_IN_FLIGHT_ATTR = "_local_mesh_open_in_flight"
_RELAY_ATTR = "_local_mesh_open_relay"
_LOOKUP_ATTR = "_local_mesh_open_lookup"
_PREPARE_CLEANUP_ATTR = "_local_mesh_open_prepare_cleanup"
_SETTING_LAST_DIR = "mesh_editor/last_local_mesh_dir"


class _Relay(QObject):
    """Delivers background local-file preparation results onto the UI thread."""

    done = Signal(int, object, str, bool)


def _normalized_path(value: object) -> str:
    return str(value or "").replace("\\", "/").strip().strip("/").casefold()


def _same_local_file(entry: object, target_path: Path) -> bool:
    prepared = getattr(entry, "prepared_path", None)
    if prepared is None:
        return False
    try:
        return Path(prepared).resolve() == target_path.resolve()
    except OSError:
        return False


def _ensure_relay(shell: object) -> _Relay:
    relay = getattr(shell, _RELAY_ATTR, None)
    if isinstance(relay, _Relay):
        return relay
    parent = shell if isinstance(shell, QObject) else None
    relay = _Relay(parent)
    setattr(shell, _RELAY_ATTR, relay)
    return relay


def cancel_folder_scan(shell: object) -> None:
    scan = getattr(shell, "_mesh_folder_scan", None)
    if scan is not None:
        scan.stop.set()
        shell._mesh_folder_scan = None
        scan.deleteLater()


def cancel_pending_local_mesh_open(shell: object) -> None:
    """Cancel any in-flight local-mesh read or optional archive enrichment."""

    cancel_folder_scan(shell)
    generation = int(getattr(shell, _GENERATION_ATTR, 0) or 0) + 1
    setattr(shell, _GENERATION_ATTR, generation)
    setattr(shell, _IN_FLIGHT_ATTR, False)
    queue = getattr(shell, _QUEUE_ATTR, None)
    if isinstance(queue, list):
        queue.clear()
    stop_events = getattr(shell, _STOP_SET_ATTR, None)
    if isinstance(stop_events, set):
        for stop_event in tuple(stop_events):
            if isinstance(stop_event, threading.Event):
                stop_event.set()
        stop_events.clear()
    lookup = getattr(shell, _LOOKUP_ATTR, None)
    if callable(getattr(lookup, "cancel", None)):
        try:
            lookup.cancel()
        except Exception:
            pass
    setattr(shell, _LOOKUP_ATTR, None)
    cleanup = getattr(shell, _PREPARE_CLEANUP_ATTR, None)
    if callable(cleanup):
        try:
            cleanup(cancel_service=True)
        except Exception:
            pass
    setattr(shell, _PREPARE_CLEANUP_ATTR, None)


def _build_dependency_context(
    entry: object,
    entries: tuple[object, ...],
    *,
    remote: bool,
) -> ArchiveWorkflowDependencyContext:
    paths: dict[str, list[object]] = {}
    basenames: dict[str, list[object]] = {}
    for item in entries:
        key = _normalized_path(getattr(item, "path", ""))
        if key:
            paths.setdefault(key, []).append(item)
        name = str(getattr(item, "basename", "") or "").casefold()
        if name:
            basenames.setdefault(name, []).append(item)
    return ArchiveWorkflowDependencyContext(
        entry,
        tuple(entries),
        MappingProxyType({key: tuple(value) for key, value in paths.items()}),
        MappingProxyType({key: tuple(value) for key, value in basenames.items()}),
        remote=remote,
    )


def _find_open_local_tab(shell: object, resolved_path: Path):
    finder = getattr(shell, "_mesh_documents", None)
    view = finder() if callable(finder) else None
    if view is None:
        return None, None
    for document in getattr(view, "documents", ()) or ():
        target = getattr(document, "_current_target_entry", None)
        current = target() if callable(target) else None
        has_session = getattr(document, "has_active_standalone_session", None)
        if callable(has_session) and has_session() and _same_local_file(current, resolved_path):
            return view, document
    return view, None


def _launch_prepared_session(
    shell: object,
    prepared: LocalMeshPreparedSource,
    entries: tuple[object, ...],
    *,
    remote: bool,
    open_in_new_tab: bool = False,
) -> bool:
    if bool(getattr(shell, "_shutting_down", False)):
        return False
    blocked = getattr(shell, "_mesh_editor_open_blocked", None)
    if callable(blocked) and blocked():
        return False
    tab = getattr(shell, "mesh_editor_tab", None)
    if tab is None:
        return False

    from cdmw.ui.mesh_editor.live_edit.end_edit_prompt import has_pending_edit

    view, existing = _find_open_local_tab(shell, prepared.source_path)
    if existing is not None and view is not None:
        view.set_active(view.index_of(existing))
        activate = getattr(shell, "_activate_tool_widget", None)
        if callable(activate):
            activate(tab)
        set_status = getattr(shell, "set_status_message", None)
        if callable(set_status):
            set_status(f"Mesh Editor is already open for {prepared.source_path.name}.")
        return True

    if view is not None:
        active_doc = getattr(view, "active", None)
        has_active = getattr(active_doc, "has_active_standalone_session", None)
        active_busy = (
            (callable(has_active) and has_active())
            or getattr(active_doc, "current_archive_selection", None) is not None
        )
        if (open_in_new_tab and active_busy) or has_pending_edit(active_doc):
            opened = view.open_new_document()
            if opened is None:
                set_status = getattr(shell, "set_status_message", None)
                if callable(set_status):
                    set_status("Close one open Mesh Editor tab before opening another mesh.", error=True)
                return False

    if not getattr(shell, "_prepare_mesh_editor_archive_launch", lambda *_a, **_kw: True)(prepared.entry):
        return False

    context = _build_dependency_context(prepared.entry, entries, remote=remote)
    tab.open_archive_session(prepared.entry, archive_dependencies=context)
    activate = getattr(shell, "_activate_tool_widget", None)
    if callable(activate):
        activate(tab)
    return True


def _resolve_optional_archive_dependencies(
    shell: object,
    generation: int,
    prepared: LocalMeshPreparedSource,
    *,
    open_in_new_tab: bool,
    on_error: Callable[[str], None] | None,
    on_cancelled: Callable[[], None] | None = None,
    on_finished: Callable[[], None] | None = None,
) -> None:
    def is_current() -> bool:
        return (
            not bool(getattr(shell, "_shutting_down", False))
            and int(getattr(shell, _GENERATION_ATTR, -1)) == generation
        )

    def launch(merged: tuple[object, ...], *, remote: bool) -> None:
        if not is_current():
            if callable(on_cancelled):
                on_cancelled()
            if callable(on_finished):
                on_finished()
            return
        try:
            opened = _launch_prepared_session(
                shell,
                prepared,
                merged,
                remote=remote,
                open_in_new_tab=open_in_new_tab,
            )
            if not opened and callable(on_cancelled):
                on_cancelled()
        except Exception as exc:
            if callable(on_error):
                on_error(str(exc))
        finally:
            if callable(on_finished):
                on_finished()

    archive = getattr(shell, "archive", None)
    bridge = getattr(archive, "archive_remote_bridge", None)
    session = getattr(bridge, "current_session", None)
    service = getattr(archive, "archive_catalogue_service", None)
    if (
        (not prepared.missing_vanilla_paths and not prepared.missing_vanilla_basenames)
        or archive is None
        or session is None
        or service is None
        or not callable(getattr(service, "resolve_entries", None))
        or not callable(getattr(service, "prepare_entries", None))
    ):
        launch(prepared.local_entries, remote=False)
        return

    from cdmw.services.archive_catalogue_service import ArchiveCatalogueService

    requests = [
        *lookup_requests(session.session_id, ArchiveLookupKind.EXACT_PATHS, prepared.missing_vanilla_paths),
        *lookup_requests(session.session_id, ArchiveLookupKind.BASENAMES, prepared.missing_vanilla_basenames),
    ]
    if not requests:
        launch(prepared.local_entries, remote=False)
        return

    fallback_launched = False

    def launch_fallback() -> None:
        nonlocal fallback_launched
        if fallback_launched or not is_current():
            return
        fallback_launched = True
        launch(prepared.local_entries, remote=False)

    def on_lookup_done(outcome) -> None:
        if not is_current():
            return
        ordered_dtos = sorted(outcome.entries, key=lambda dto: not getattr(dto, "is_active_override", False))
        chosen_by_path: dict[str, object] = {}
        for dto in ordered_dtos:
            key = _normalized_path(getattr(dto, "path", ""))
            if key and key not in chosen_by_path:
                chosen_by_path[key] = dto
        dtos_by_id = {dto.entry_id: dto for dto in chosen_by_path.values()}
        if not dtos_by_id:
            launch_fallback()
            return

        ui_generation = int(getattr(getattr(bridge, "controller", None), "generation", 0) or 0)
        prepare_request_id: str | None = None
        collected: dict[int, object] = {}
        finished = False

        def disconnect() -> None:
            for signal_name, handler in (
                ("batch_ready", on_batch),
                ("result_ready", on_result),
                ("request_failed", on_failed),
                ("request_cancelled", on_cancelled),
            ):
                signal = getattr(service, signal_name, None)
                if signal is not None:
                    try:
                        signal.disconnect(handler)
                    except (RuntimeError, TypeError):
                        pass

        def cleanup(*, cancel_service: bool = True) -> None:
            nonlocal finished
            if finished:
                return
            finished = True
            disconnect()
            if getattr(shell, _PREPARE_CLEANUP_ATTR, None) is cleanup:
                setattr(shell, _PREPARE_CLEANUP_ATTR, None)
            if cancel_service and prepare_request_id is not None:
                try:
                    service.cancel(prepare_request_id)
                except (AttributeError, RuntimeError):
                    pass

        def accept_payload(payload: object) -> bool:
            if not isinstance(payload, PrepareEntriesResult) or payload.session_id != session.session_id:
                return False
            for item in payload.items:
                if item.entry.entry_id in dtos_by_id:
                    collected[item.entry.entry_id] = item
            return True

        def on_batch(req_id: str, _operation: str, payload: object) -> None:
            if not finished and prepare_request_id is not None and str(req_id) == prepare_request_id:
                accept_payload(payload)

        def on_result(req_id: str, _operation: str, payload: object) -> None:
            if finished or prepare_request_id is None or str(req_id) != prepare_request_id:
                return
            ok = accept_payload(payload)
            cleanup(cancel_service=False)
            if not is_current():
                return
            if not ok:
                launch_fallback()
                return
            seen_paths = {_normalized_path(getattr(item, "path", "")) for item in prepared.local_entries}
            added_vanilla: list[object] = []
            for entry_id, item in collected.items():
                dto = dtos_by_id.get(entry_id)
                if dto is None:
                    continue
                key = _normalized_path(getattr(dto, "path", ""))
                if not key or key in seen_paths:
                    continue
                seen_paths.add(key)
                vanilla_entry = ArchiveCatalogueService.compatibility_entry(dto)
                vanilla_entry.prepared_path = Path(item.prepared_path)
                vanilla_entry.prepared_size = item.size
                vanilla_entry.prepared_sha256 = item.sha256
                vanilla_entry.prepared_note = str(item.note or "")
                added_vanilla.append(vanilla_entry)
            launch((*prepared.local_entries, *added_vanilla), remote=bool(added_vanilla))

        def on_failed(req_id: str, _error: object) -> None:
            if not finished and prepare_request_id is not None and str(req_id) == prepare_request_id:
                cleanup(cancel_service=False)
                launch_fallback()

        def on_cancelled(req_id: str) -> None:
            if not finished and prepare_request_id is not None and str(req_id) == prepare_request_id:
                cleanup(cancel_service=False)
                if is_current():
                    launch_fallback()
                else:
                    if callable(on_cancelled):
                        on_cancelled()
                    if callable(on_finished):
                        on_finished()

        setattr(shell, _PREPARE_CLEANUP_ATTR, cleanup)
        for signal_name, handler in (
            ("batch_ready", on_batch),
            ("result_ready", on_result),
            ("request_failed", on_failed),
            ("request_cancelled", on_cancelled),
        ):
            signal = getattr(service, signal_name, None)
            if signal is not None:
                signal.connect(handler)

        try:
            prepare_request_id = str(
                service.prepare_entries(
                    PrepareEntriesRequest(session.session_id, tuple(dtos_by_id)),
                    ui_generation=ui_generation,
                    dmm_overlay=True,
                )
            )
        except Exception:
            cleanup(cancel_service=False)
            launch_fallback()

    start_live_catalogue_lookup(
        shell,
        _LOOKUP_ATTR,
        tuple(requests),
        on_done=on_lookup_done,
        on_error=lambda _message: launch_fallback(),
    )


def _drain_local_mesh_queue(shell: object) -> None:
    if bool(getattr(shell, "_shutting_down", False)):
        return
    if bool(getattr(shell, _IN_FLIGHT_ATTR, False)):
        return
    queue = getattr(shell, _QUEUE_ATTR, None)
    if not isinstance(queue, list) or not queue:
        return
    item = queue.pop(0)
    _start_local_mesh_open_item(shell, **item)


def _finish_local_mesh_open(shell: object, generation: int | None = None) -> None:
    if (
        generation is not None
        and int(getattr(shell, _GENERATION_ATTR, -1)) != generation
        and not bool(getattr(shell, "_shutting_down", False))
    ):
        return
    setattr(shell, _IN_FLIGHT_ATTR, False)
    _drain_local_mesh_queue(shell)


def open_local_mesh_file(
    shell: object,
    mesh_path: Path | str,
    *,
    mod_root: Path | str | None = None,
    display_name: str = "",
    open_in_new_tab: bool = False,
    supersede_pending: bool = True,
    on_error: Callable[[str], None] | None = None,
    on_cancelled: Callable[[], None] | None = None,
) -> bool:
    """Open a standalone/non-vanilla loose mesh file off the UI thread."""

    if bool(getattr(shell, "_shutting_down", False)):
        return False
    blocked = getattr(shell, "_mesh_editor_open_blocked", None)
    if callable(blocked) and blocked():
        return False

    if supersede_pending:
        cancel_pending_local_mesh_open(shell)
    raw_path = Path(mesh_path).expanduser()
    try:
        resolved_candidate = raw_path.resolve()
    except OSError:
        resolved_candidate = raw_path
    view, existing = _find_open_local_tab(shell, resolved_candidate)
    if existing is not None and view is not None:
        view.set_active(view.index_of(existing))
        tab = getattr(shell, "mesh_editor_tab", None)
        activate = getattr(shell, "_activate_tool_widget", None)
        if callable(activate) and tab is not None:
            activate(tab)
        set_status = getattr(shell, "set_status_message", None)
        if callable(set_status):
            set_status(f"Mesh Editor is already open for {resolved_candidate.name}.")
        return True

    item = {
        "raw_path": raw_path,
        "mod_root": Path(mod_root) if mod_root is not None else None,
        "display_name": display_name,
        "open_in_new_tab": bool(open_in_new_tab),
        "on_error": on_error,
        "on_cancelled": on_cancelled,
    }
    queue = getattr(shell, _QUEUE_ATTR, None)
    if not isinstance(queue, list):
        queue = []
        setattr(shell, _QUEUE_ATTR, queue)
    if bool(getattr(shell, _IN_FLIGHT_ATTR, False)):
        queue.append(item)
        return True
    _start_local_mesh_open_item(shell, **item)
    return True


def _start_local_mesh_open_item(
    shell: object,
    *,
    raw_path: Path,
    mod_root: Path | None,
    display_name: str,
    open_in_new_tab: bool,
    on_error: Callable[[str], None] | None,
    on_cancelled: Callable[[], None] | None = None,
) -> None:
    setattr(shell, _IN_FLIGHT_ATTR, True)
    generation = int(getattr(shell, _GENERATION_ATTR, 0) or 0)
    stop_event = threading.Event()
    stop_events = getattr(shell, _STOP_SET_ATTR, None)
    if not isinstance(stop_events, set):
        stop_events = set()
        setattr(shell, _STOP_SET_ATTR, stop_events)
    stop_events.add(stop_event)

    label = str(display_name or raw_path.name or "mesh").strip()
    set_status = getattr(shell, "set_status_message", None)
    if callable(set_status):
        set_status(f"Loading local mesh {label}...", tool_key="mesh_editor")

    relay = _ensure_relay(shell)

    def _report_error(message: str) -> None:
        if callable(on_error):
            on_error(message)
        elif callable(set_status):
            set_status(f"Could not open local mesh: {message}", error=True, tool_key="mesh_editor")

    def _on_done(done_gen: int, payload: object, error: str, new_tab: bool) -> None:
        if done_gen != int(getattr(shell, _GENERATION_ATTR, -1)) or bool(getattr(shell, "_shutting_down", False)):
            if callable(on_cancelled):
                on_cancelled()
            _finish_local_mesh_open(shell, done_gen)
            return
        if error or not isinstance(payload, LocalMeshPreparedSource):
            _report_error(error or "Local mesh preparation failed.")
            _finish_local_mesh_open(shell, done_gen)
            return
        _resolve_optional_archive_dependencies(
            shell,
            done_gen,
            payload,
            open_in_new_tab=new_tab,
            on_error=_report_error,
            on_cancelled=on_cancelled,
            on_finished=lambda: _finish_local_mesh_open(shell, done_gen),
        )

    try:
        relay.done.disconnect()
    except (RuntimeError, TypeError):
        pass
    relay.done.connect(_on_done)

    captured_mod_root = mod_root
    captured_new_tab = bool(open_in_new_tab)

    def _worker() -> None:
        try:
            prepared = prepare_local_mesh_source(
                raw_path,
                mod_root=captured_mod_root,
                stop_event=stop_event,
            )
            error_text = ""
        except Exception as exc:  # noqa: BLE001 - reported safely on UI thread
            prepared = None
            error_text = str(exc) or type(exc).__name__
        finally:
            stop_events.discard(stop_event)
        if stop_event.is_set():
            return
        try:
            relay.done.emit(generation, prepared, error_text, captured_new_tab)
        except RuntimeError:
            pass

    threading.Thread(target=_worker, name="cdmw-local-mesh-open", daemon=True).start()


def prompt_open_local_mesh(shell: object, parent: QWidget | None = None) -> bool:
    """Ask the user for a local ``.pac``, ``.pam``, or ``.pamlod`` file and open it."""

    blocked = getattr(shell, "_mesh_editor_open_blocked", None)
    if callable(blocked) and blocked():
        return False
    settings = getattr(shell, "settings", None)
    start_dir = str(settings.value(_SETTING_LAST_DIR, "") or "") if settings is not None else ""
    dialog_parent = parent if isinstance(parent, QWidget) else (shell if isinstance(shell, QWidget) else None)
    chosen, _selected_filter = QFileDialog.getOpenFileName(
        dialog_parent,
        "Open Local Mesh",
        start_dir,
        "Crimson Desert Meshes (*.pac *.pam *.pamlod);;All files (*)",
    )
    if not chosen:
        return False
    path = Path(chosen)
    if settings is not None:
        settings.setValue(_SETTING_LAST_DIR, str(path.parent))
    open_local_mesh_file(shell, path)
    return True


__all__ = [
    "cancel_pending_local_mesh_open",
    "open_local_mesh_file",
    "prompt_open_local_mesh",
]
