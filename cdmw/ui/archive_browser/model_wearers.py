"""Which character appearances wear a model, asked from the archive helper.

Appearance files name prefabs, not models, so searching them for a model's file name misses
most armor. The helper's NPC catalogue has read the prefabs in between.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QObject

from cdmw.domain.archives.npc_catalogue import NpcWearersRequest, NpcWearersResult

#: Appearance path to the names of the characters that use it.
WearingAppearances = dict[str, tuple[str, ...]]


def wearing_appearances(result: NpcWearersResult) -> WearingAppearances:
    """The appearances in ``result`` in its order, which puts named characters first."""

    found: dict[str, list[str]] = {}
    for wearer in result.wearers:
        path = wearer.appearance_path.replace("\\", "/").strip("/")
        if not path:
            continue
        names = found.setdefault(path, [])
        name = wearer.row.display_name or wearer.row.internal_name
        if name and name not in names:
            names.append(name)
    return {path: tuple(names) for path, names in found.items()}


class ModelWearersLookup(QObject):
    """Build the NPC catalogue if needed, then list the appearances that wear one model.

    ``on_done`` always runs once unless the lookup is cancelled. It gets an empty mapping when the
    helper cannot answer, so the caller can fall back to its own search.
    """

    def __init__(
        self,
        service: object,
        session_id: str,
        model_path: str,
        *,
        ui_generation: int,
        on_done: Callable[[WearingAppearances], None],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._session_id = session_id
        self._model_path = model_path
        self._generation = ui_generation
        self._on_done = on_done
        self._request_id: str | None = None
        self._finished = False

    def start(self) -> None:
        self._service.result_ready.connect(self._handle_result)
        self._service.request_failed.connect(self._handle_failure)
        self._service.request_cancelled.connect(self._handle_failure)
        self._submit(lambda: self._service.build_npc_catalog(self._session_id, ui_generation=self._generation))

    def cancel(self) -> None:
        request_id = self._request_id
        if self._finish() and request_id is not None:
            self._service.cancel(request_id)

    def _submit(self, start: Callable[[], str]) -> None:
        try:
            self._request_id = start()
        except Exception:  # noqa: BLE001 - an older helper or a closed session; the caller falls back
            self._complete({})

    def _handle_result(self, request_id: str, _operation: str, result: object) -> None:
        if self._finished or request_id != self._request_id:
            return
        if isinstance(result, NpcWearersResult):
            self._complete(wearing_appearances(result))
            return
        request = NpcWearersRequest(self._session_id, self._model_path)
        self._submit(lambda: self._service.find_npc_wearers(request, ui_generation=self._generation))

    def _handle_failure(self, request_id: str, _error: object = None) -> None:
        if not self._finished and request_id == self._request_id:
            self._complete({})

    def _complete(self, appearances: WearingAppearances) -> None:
        if self._finish():
            self._on_done(appearances)

    def _finish(self) -> bool:
        if self._finished:
            return False
        self._finished = True
        self._request_id = None
        self._service.result_ready.disconnect(self._handle_result)
        self._service.request_failed.disconnect(self._handle_failure)
        self._service.request_cancelled.disconnect(self._handle_failure)
        self.deleteLater()
        return True


def start_model_wearers_lookup(
    owner: object, model_path: str, on_done: Callable[[WearingAppearances], None]
) -> bool:
    """Ask who wears ``model_path``; False when the loaded archives have no helper that knows."""

    archive = getattr(owner, "archive", owner)
    service = getattr(archive, "archive_catalogue_service", None)
    bridge = getattr(archive, "archive_remote_bridge", None)
    session = getattr(bridge, "current_session", None)
    if session is None or not getattr(service, "npc_catalog_available", False):
        return False
    previous = getattr(owner, "_model_wearers_lookup", None)
    if previous is not None:
        previous.cancel()

    def finished(appearances: WearingAppearances) -> None:
        owner._model_wearers_lookup = None
        on_done(appearances)

    lookup = ModelWearersLookup(
        service,
        session.session_id,
        model_path,
        ui_generation=int(getattr(getattr(bridge, "controller", None), "generation", 0) or 0),
        on_done=finished,
        parent=owner if isinstance(owner, QObject) else None,
    )
    owner._model_wearers_lookup = lookup
    lookup.start()
    return True


__all__ = ["ModelWearersLookup", "WearingAppearances", "start_model_wearers_lookup", "wearing_appearances"]
