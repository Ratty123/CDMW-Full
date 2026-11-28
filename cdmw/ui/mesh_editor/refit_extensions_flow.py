"""UI-thread side of the Rust Morph & Refit page's port and batch controls.

``refit_port_outfit`` (Cross-Body Port...) opens CDMW's Port Outfit window for
the loaded outfit and body; the worker stores what it returns. ``refit_batch``
picks outfits with the Refit archive picker (the worker reads their bytes and
keeps the list on the authoring session), and starts, cancels or reveals
results of the application's shared batch queue, which runs on its own thread.
Queue progress is pushed to the helper as ``refit_batch`` host events.
Everything here only reads archives; batch output goes to CDMW's workspace and
an optional DMM pack folder the user picks.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import nullcontext
from pathlib import Path
import time
from typing import Any
from uuid import uuid4

from PySide6.QtCore import QObject, Slot

from cdmw.services.mesh_rust_contract import RUST_HOST_REFIT_BATCH_CAPABILITY

#: Batch actions the tab performs itself before the worker answers.
PREPARED_BATCH_ACTIONS = frozenset({"add_outfit", "start", "cancel", "show_flagged"})
_BRIDGE_ATTR = "_refit_batch_bridge"


def _shadow_context(session):
    service = getattr(session, "shadow_service", None)
    sid = getattr(session, "shadow_session_id", "")
    shadow = service._session(sid)
    lock = getattr(shadow, "export_lock", None)
    with lock if lock is not None else nullcontext():
        return shadow.archive_refit_context, service, sid


def _body_and_outfit(session):
    from cdmw.services.mesh_archive_refit import archive_refit_body_assets

    context, service, sid = _shadow_context(session)
    if context is None:
        raise ValueError("Load a body and garments in Morph & Refit first.")
    try:  # the state the worker's last reply remembered: no runtime query on the UI thread
        morph = service.cached_morph_state(sid)
    except (KeyError, RuntimeError, TypeError, ValueError):
        morph = None
    bodies = tuple(archive_refit_body_assets(context, morph) or ())
    if len(bodies) != 1:
        raise ValueError("Load one body for the Fit to follow.")
    body_ids = {bodies[0].entry.identity}
    outfits = [asset for asset in context.assets if asset.entry.identity not in body_ids]
    if not outfits:
        raise ValueError("Load the outfit before choosing a port.")
    return context, bodies[0], outfits[0]


def _owner(tab):
    from cdmw.ui.shell.tab_registry import DetachedToolWindow

    owner = tab.window()
    return owner.owner if isinstance(owner, DetachedToolWindow) else owner


def _prepare_port(tab, session, event) -> dict[str, Any]:
    from cdmw.services.mesh_refit_cross_body import detect_cross_body
    from cdmw.services.mesh_refit_reference_lookup import _dependencies
    from cdmw.ui.mesh_editor.archive_refit_flow import choose_cross_body_port

    args = dict(event.get("arguments") or {})
    if args.get("action") != "choose":
        return event
    context, body, outfit = _body_and_outfit(session)
    if detect_cross_body(str(outfit.entry.path), str(body.entry.path)) is None:
        raise ValueError("The body and the outfit use the same rig; no port is needed.")
    tab._archive_refit_picker_active = True
    try:
        chosen = choose_cross_body_port(_owner(tab), outfit.entry, body.entry, _dependencies(context))
    except ValueError:
        return {**event, "arguments": {"action": "choose", "_cancelled": True}}
    finally:
        tab._archive_refit_picker_active = False
    if chosen is None:  # Fit without porting
        return {**event, "arguments": {"action": "clear"}}
    return {**event, "arguments": {"action": "choose", "_cross_body": chosen.to_dict()}}


# ----- the batch queue ---------------------------------------------------------------------------


def _queue():
    from cdmw.workers.mesh_refit_batch_worker import shared_refit_batch_queue

    return shared_refit_batch_queue()


class RefitBatchBridge(QObject):
    """Forwards the shared queue's progress to the tab's helper; parented to the tab."""

    def __init__(self, tab, queue) -> None:
        super().__init__(tab)
        self._tab = tab
        self.queue = queue
        self.progress: dict[int, str] = {}
        self.outfits: list[str] = []
        self.message = ""
        self.failure = ""
        queue.item_started.connect(self._started)
        queue.item_progress.connect(self._progress)
        queue.item_finished.connect(self._finished)
        queue.completed.connect(self._completed)
        queue.failed.connect(self._failed)
        queue.busy_changed.connect(self._busy)
        if queue.busy:
            self._sync_from_queue()

    def _sync_from_queue(self) -> None:
        if not self.outfits and self.queue.busy:
            active_req = getattr(getattr(self.queue, "_worker", None), "request", None)
            if active_req is not None:
                self.outfits = [str(getattr(getattr(o, "entry", o), "path", "")) for o in getattr(active_req, "outfits", ()) or ()]
        for idx in getattr(self.queue, "results", {}):
            self.progress.pop(int(idx), None)

    def state(self) -> dict[str, Any]:
        queue = self.queue
        if not self.outfits and queue.busy:
            self._sync_from_queue()
        report = queue.last_report
        finished = [{"index": int(index), **result.to_dict()} for index, result in sorted(queue.results.items())]
        return {
            "busy": bool(queue.busy), "outfits": list(self.outfits),
            "progress": {str(index): text for index, text in sorted(self.progress.items())},
            "finished": finished,
            "report": None if report is None else {
                "counts": report.counts, "cancelled": report.cancelled, "bundle_path": report.bundle_path,
                "bundle_note": report.bundle_note, "flagged": [result.outfit for result in report.flagged()]},
            "message": self.message, "failure": self.failure,
        }

    def push(self) -> bool:
        tab = self._tab
        if RUST_HOST_REFIT_BATCH_CAPABILITY not in tuple(getattr(tab, "standalone_rust_capabilities", ()) or ()):
            return False
        return bool(tab._send_rust_message(tab._rust_host_message("refit_batch", request_id=0,
                                                                     extra={"state": self.state()})))

    @Slot(int, str)
    def _started(self, index, path) -> None:
        self.progress[int(index)] = f"Fitting {Path(str(path)).name}..."
        self.push()

    @Slot(int, str)
    def _progress(self, index, message) -> None:
        self.progress[int(index)] = str(message)
        self.push()

    @Slot(int, object)
    def _finished(self, index, _result) -> None:
        self.progress.pop(int(index), None)
        self.push()

    @Slot(object)
    def _completed(self, report) -> None:
        self.progress.clear()
        counts = report.counts
        self.message = (f"Batch finished: {counts.get('pass', 0)} Pass, {counts.get('pass_with_warnings', 0)} with "
                        f"warnings, {counts.get('needs_manual_touch_up', 0)} need touch-up, "
                        f"{counts.get('failed', 0)} failed" + (" (cancelled)." if report.cancelled else "."))
        self.push()

    @Slot(str)
    def _failed(self, message) -> None:
        self.progress.clear()
        self.failure = str(message)
        self.push()

    @Slot(bool)
    def _busy(self, _busy) -> None:
        self.push()


def batch_bridge(tab) -> RefitBatchBridge:
    bridge = getattr(tab, _BRIDGE_ATTR, None)
    if bridge is None:
        bridge = RefitBatchBridge(tab, _queue())
        setattr(tab, _BRIDGE_ATTR, bridge)
    return bridge


def _batch_recipe(context, args: Mapping[str, Any]):
    from cdmw.domain.mesh.body_hiding import BODY_HIDING_KEY, BodyHidingChoice
    from cdmw.domain.mesh.jiggle_transfer import JIGGLE_TRANSFER_KEY, JiggleTransferSettings
    from cdmw.domain.mesh.refit_batch import RefitBatchRecipe
    from cdmw.services.mesh_refit_cross_body import session_cross_body

    jiggle = context.refit_extension(JIGGLE_TRANSFER_KEY)
    hiding = context.refit_extension(BODY_HIDING_KEY)
    return RefitBatchRecipe(
        reference_body=bool(args.get("reference_body", True)), body_weights=bool(args.get("body_weights", True)),
        cross_body=session_cross_body(context),
        jiggle=JiggleTransferSettings.from_dict(jiggle) if jiggle else None,
        body_hiding=BodyHidingChoice.from_dict(hiding) if hiding else None,
        name="Morph & Refit batch")


def _start_batch(tab, session, args: Mapping[str, Any], bridge: RefitBatchBridge) -> None:
    from PySide6.QtWidgets import QFileDialog

    from cdmw.domain.packages.layout import sanitize_mod_package_folder_name
    from cdmw.domain.workspace import workspace_paths
    from cdmw.services.mesh_refit_batch import RefitBatchRequest
    from cdmw.services.mesh_refit_reference_lookup import _dependencies

    queue = bridge.queue
    if queue.busy:
        raise ValueError("A batch is already running; cancel it or wait for it to finish.")
    outfits = tuple(getattr(session, "refit_batch_outfits", ()) or ())
    if not outfits:
        raise ValueError("Add outfits to the batch first.")
    context, body, _outfit = _body_and_outfit(session)
    body_data = bytes(getattr(body.source, "original_data", b"") or b"")
    if not body_data:
        raise ValueError("The body has no PAC bytes to fit to; load it again.")
    bundle_root = None
    title = str(args.get("bundle_name") or "Refit outfits").strip()[:80] or "Refit outfits"
    if args.get("bundle"):
        tab._archive_refit_picker_active = True
        try:
            folder = QFileDialog.getExistingDirectory(_owner(tab), tab.tr("Folder for the batch DMM pack"))
        finally:
            tab._archive_refit_picker_active = False
        if not folder:
            raise ValueError("Batch not started: no folder was chosen for the DMM pack.")
        safe_folder_name = sanitize_mod_package_folder_name(title)
        base_folder = Path(folder).resolve()
        candidate_bundle = (base_folder / safe_folder_name).resolve()
        if candidate_bundle.parent != base_folder:
            raise ValueError("Refit bundle folder name must stay directly inside the chosen folder.")
        bundle_root = base_folder / safe_folder_name
    request_id = queue.next_request_id()
    settings_path = Path(str(tab.settings.fileName() or "settings.ini")).expanduser()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    work = workspace_paths(settings_path.parent)["archive_cache_root"] / "mesh_refit_batch" / (
        f"{stamp}-{request_id}-{uuid4().hex[:6]}")
    request = RefitBatchRequest(request_id, _batch_recipe(context, args), body.entry, body_data, outfits, work,
                                body_dependencies=_dependencies(context), bundle_root=bundle_root,
                                bundle_title=title)
    try:
        queue.start(request)
    except RuntimeError as exc:
        raise ValueError(str(exc)) from None
    bridge.outfits = [str(outfit.entry.path) for outfit in outfits]
    bridge.progress.clear()
    bridge.failure = ""
    bridge.message = f"Batch started: {len(outfits)} outfit(s). Results go to {work}."


def _prepare_batch(tab, session, event) -> dict[str, Any]:
    args = dict(event.get("arguments") or {})
    action = str(args.get("action", "") or "")
    if action not in PREPARED_BATCH_ACTIONS:
        return event
    bridge = batch_bridge(tab)
    prepared: dict[str, Any] = {"action": action, "_prepared": True}
    if action == "add_outfit":
        from cdmw.ui.mesh_editor.archive_refit_flow import ArchiveRefitPickerController

        controller = getattr(tab, "_archive_refit_picker", None)
        if controller is None:
            controller = ArchiveRefitPickerController(_owner(tab))
            tab._archive_refit_picker = controller
        tab._archive_refit_picker_active = True
        try:
            entry, dependencies = controller.choose(tab._current_target_entry(), "armor")
        finally:
            tab._archive_refit_picker_active = False
        prepared.update(_outfit_entry=entry, _outfit_dependencies=dependencies)
    elif action == "start":
        _start_batch(tab, session, args, bridge)
    elif action == "cancel":
        bridge.queue.cancel()
        bridge.message = "Cancelling: the current outfit stops before its next stage."
    elif action == "show_flagged":
        outfit = str(args.get("outfit", "") or "")
        report = bridge.queue.last_report
        flagged = {result.outfit.casefold() for result in (report.flagged() if report is not None else ())}
        if outfit.casefold() not in flagged:
            raise ValueError("That outfit is not flagged in the last batch.")
        archive = getattr(_owner(tab), "archive", None)
        reveal = getattr(archive, "_reveal_archive_path_in_live_catalogue", None)
        if not callable(reveal) or not reveal(outfit):
            raise ValueError("Browse Archives could not show that outfit; load the archive catalogue first.")
        bridge.message = f"{Path(outfit).name} is selected in Browse; finish this edit, then open it."
    bridge.push()
    return {**event, "arguments": prepared}


def prepare_refit_extension_event(tab, session, event) -> dict[str, Any]:
    command = str(event.get("command", "") or "")
    if command == "refit_port_outfit":
        return _prepare_port(tab, session, event)
    if command == "refit_batch":
        return _prepare_batch(tab, session, event)
    return event


def push_on_ready(tab) -> bool:
    """An editor that (re)opens while a batch runs, or after one finished, shows it at once.

    Never creates the application's queue: without one there is nothing to show.
    """
    from PySide6.QtCore import QCoreApplication

    from cdmw.workers.mesh_refit_batch_worker import _SHARED_ATTRIBUTE

    bridge = getattr(tab, _BRIDGE_ATTR, None)
    if bridge is None:
        queue = getattr(QCoreApplication.instance(), _SHARED_ATTRIBUTE, None)
        if queue is None or getattr(queue, "_closed", False) or not (queue.busy or queue.last_report):
            return False
        bridge = batch_bridge(tab)
    return bridge.push()


def after_command(tab, event: Mapping[str, Any]) -> None:
    """After a batch list edit, show the helper the new list with the queue's state."""
    if str(event.get("command", "")) != "refit_batch":
        return
    bridge = getattr(tab, _BRIDGE_ATTR, None)
    if bridge is not None:
        bridge.push()


__all__ = ["PREPARED_BATCH_ACTIONS", "RefitBatchBridge", "after_command", "batch_bridge",
           "prepare_refit_extension_event", "push_on_ready"]
