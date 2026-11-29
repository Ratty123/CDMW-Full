"""The studios' "Add to Active Project (.cdmwproj)" button (plan #6).

A studio gives `AddToProjectAction` a `collect()` that runs on the UI thread and returns
the default component title and a `prepare(stop_event, title)` that runs on the worker and gives
the `make` from `cdmw.services.studio_project_components`. The action asks for the title,
then reads, adds and saves the project in one committing job. With no Active Project it
asks for a project folder, which then becomes the Active Project. Every add is announced
on `project_events()`, so an open Drafts & Mods workspace reloads the project.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QCoreApplication, QObject, Signal
from PySide6.QtWidgets import QFileDialog, QInputDialog, QPushButton, QWidget

from cdmw.workers.project_jobs import ProjectJobRunner

BUTTON_TEXT = "Add to Active Project (.cdmwproj, experimental)"
_EVENTS_ATTRIBUTE = "_cdmw_project_events"


class ProjectEvents(QObject):
    #: A studio added or replaced a component in the project folder (str).
    component_added = Signal(str)


def project_events() -> ProjectEvents:
    """One `ProjectEvents` per application."""

    app = QCoreApplication.instance()
    events = getattr(app, _EVENTS_ATTRIBUTE, None) if app is not None else None
    if events is None:
        events = ProjectEvents(app)
        if app is not None:
            setattr(app, _EVENTS_ATTRIBUTE, events)
    return events


def window_draft_root(widget: QWidget) -> str:
    """The Drafts & Mods root the main window uses ("" outside the main window)."""

    getter = getattr(widget.window(), "_mesh_saved_work_root", None)
    try:
        return str(getter()) if callable(getter) else ""
    except (OSError, RuntimeError, TypeError, ValueError):
        return ""


class AddToProjectAction(QObject):
    """One studio's Add to Active Project button and its job."""

    #: (message, is_error)
    status = Signal(str, bool)
    #: The `StudioAddResult` of a finished add.
    added = Signal(object)

    def __init__(
        self,
        owner: QWidget,
        *,
        kind: str,
        studio: str,
        collect: Callable[[], tuple[str, Callable[[object], object]]],
        draft_root: Optional[Callable[[], object]] = None,
    ) -> None:
        super().__init__(owner)
        self._owner = owner
        self._kind = kind
        self._studio = studio
        self._collect = collect
        self._draft_root = draft_root or (lambda: window_draft_root(owner))
        self._pending: Optional[tuple[str, Callable]] = None
        self.button = QPushButton(self.tr("Add to Active Project (.cdmwproj, experimental)"), owner)
        self.button.setObjectName(f"{studio}AddToActiveProject")
        self.button.setToolTip(self.tr(
            "Add these edits to the project open in Drafts & Mods as one component. Adding again under the same "
            "name replaces that component."))
        self.button.clicked.connect(self.trigger)
        self.jobs = ProjectJobRunner(self, name=f"cdmwproj-add-{studio}")
        self.jobs.finished.connect(self._finished)
        self.jobs.failed.connect(lambda _generation, _name, message: self._report(message, True))
        self.jobs.busy_changed.connect(lambda busy: self.button.setEnabled(not busy))

    def trigger(self) -> None:
        if self.jobs.busy:
            return
        try:
            title, prepare = self._collect()
        except ValueError as exc:
            self._report(str(exc), True)
            return
        title, ok = QInputDialog.getText(self._owner, self.tr("Add to Active Project"), self.tr("Component name:"),
                                         text=str(title or ""))
        if not ok or not title.strip():
            return
        self._start(title.strip(), prepare, None)

    def _start(self, title: str, prepare: Callable, project_dir: Optional[Path]) -> None:
        from cdmw.services import studio_project_components as studio

        draft_root = str(self._draft_root() or "")
        kind, name = self._kind, self._studio

        def job(stop, _log):
            try:
                folder = studio.resolve_project(draft_root, project_dir)
            except studio.NoActiveProject:
                return "no_active", (title, prepare)
            make = prepare(stop, title)
            return "added", studio.add_studio_component(folder, kind, title, make, studio=name, stop_event=stop)

        self._report(self.tr("Adding {title} to the project...").format(title=title), False)
        self.jobs.start("add", job, commits=True)

    def _finished(self, _generation: int, _name: str, result: object) -> None:
        kind, payload = result
        if kind == "no_active":
            folder = QFileDialog.getExistingDirectory(self._owner, self.tr(
                "No project is open in Drafts & Mods. Choose a project folder (holding cdmwproj.json)"))
            if folder:
                self._start(payload[0], payload[1], Path(folder))
            else:
                self._report(self.tr("Nothing was added: open or create a project in Drafts & Mods first."), True)
            return
        verb = self.tr("Replaced {title} in {project}.") if payload.replaced is not None else self.tr(
            "Added {title} to {project}.")
        self._report(verb.format(title=payload.component.title, project=payload.project.name), False)
        project_events().component_added.emit(str(payload.project_dir))
        self.added.emit(payload)

    def _report(self, message: str, error: bool) -> None:
        self.status.emit(message, error)

    def request_shutdown(self) -> None:
        self.jobs.request_shutdown()

    def wait(self, timeout: float = 5.0) -> bool:
        return self.jobs.wait(timeout)


__all__ = ["AddToProjectAction", "BUTTON_TEXT", "ProjectEvents", "project_events", "window_draft_root"]
