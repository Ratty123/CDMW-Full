"""Build the Prefabs & World tab and run its Atmosphere & Weather reads and exports.

The Archive Browser owns the game folder, the archive reads and the shell's
utility worker, so it builds the tab, as it builds Speed & Prefabs. Opening the
tab looks the 32 presets, 2 XMLs and linked textures up by exact path in the
archive tables and reads only those files, on the worker. Exports run there
too. The game archives are only read (experimental, untested in game).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QFileDialog, QMessageBox
from shiboken6 import isValid

from cdmw.domain.atmosphere import catalog
from cdmw.services.archive_read_service import read_archive_entry_data
from cdmw.services.atmosphere_service import (
    AtmosphereEdits,
    AtmosphereError,
    AtmosphereExportResult,
    AtmosphereLibrary,
    export_atmosphere_mod,
    find_atmosphere_entries,
    load_atmosphere_library,
    mod_destination,
    read_atmosphere_mod,
)
from cdmw.ui.archive_browser.shell_idle import run_task_when_shell_idle
from cdmw.ui.prefabs_world.workspace import ATMOSPHERE_PAGE, SHIP_PARTS_PAGE, SPEED_PREFABS_PAGE, TOOL_KEY

COMMAND_ID = "browse.atmosphere_studio"
COMMAND_LABEL = "Atmosphere & Weather (Experimental)"
EXPORT_TITLE = "Export Atmosphere Mod (Experimental)"


def _read(entry) -> bytes:
    return read_archive_entry_data(entry)[0]


class _AtmosphereRelay(QObject):
    """Carries the worker's progress lines to the page on the UI thread."""

    message = Signal(str)


@dataclass(frozen=True, slots=True)
class _ExportPlan:
    parent: Path
    sent: bool
    title: str
    author: str
    version: str
    description: str
    make_zip: bool


class ArchiveAtmosphereActionsMixin:
    """Prefabs & World: Atmosphere & Weather."""

    def create_prefabs_world_workspace(self):
        """The Prefabs & World tab; opening it reads the environment presets on the worker."""

        from cdmw.ui.prefabs_world.atmosphere_page import AtmosphereActions, AtmospherePage
        from cdmw.ui.prefabs_world.workspace import PrefabsWorldWorkspace

        state: dict[str, object] = {}
        self._atmosphere_state = state
        actions = AtmosphereActions(draft_path=self._atmosphere_draft_path())
        page = AtmospherePage(actions)
        actions.reload = lambda: self._load_atmosphere(page, force=True)
        actions.export = lambda edits: self._export_atmosphere(page, edits)
        actions.open_mod = lambda: self._open_atmosphere_mod(page)
        actions.open_texture = self._open_atmosphere_texture
        actions.browse = self._show_atmosphere_file_in_browser
        workspace = PrefabsWorldWorkspace(page, on_show=lambda: self._load_atmosphere(page))
        workspace.add_page(SHIP_PARTS_PAGE, "Ship Parts", self._ship_parts_slot())
        workspace.add_page(SPEED_PREFABS_PAGE, "Prefabs", self._speed_prefabs_slot())
        self._prefabs_world_workspace = workspace
        return workspace

    def _speed_prefabs_slot(self):
        """Prefabs with speed values, the Prefab Inspector and Scale Listed Prefabs (once Speed & Prefabs').

        The page belongs to the Speed workspace; it is built when first shown and reads nothing
        until a search starts.
        """

        from cdmw.ui.speed_prefabs.hosting import HostedPageSlot

        def provide():
            found = self.speed_workspace_page("prefabs") if hasattr(self, "speed_workspace_page") else None
            if found is None:
                return None
            shell = getattr(self, "shell", None)
            localizer = getattr(shell, "ui_localizer", None)
            if localizer is not None and localizer.language_code != "en":
                localizer.apply(found[1])
            return found[1]

        def shown():
            workspace = getattr(self, "_speed_workspace", None)
            if workspace is not None:
                workspace.page_shown("prefabs")

        return HostedPageSlot(provide, on_shown=shown, object_name="prefabsWorldSpeedPrefabs")

    def _atmosphere_draft_path(self) -> Optional[Path]:
        shell = getattr(self, "shell", None)
        settings_path = getattr(shell, "settings_file_path", None)
        if settings_path is None:
            return None
        return Path(settings_path).parent / "drafts" / "atmosphere_weather_draft.json"

    def _load_atmosphere(self, page, *, force: bool = False) -> None:
        """Look the presets up and read them on the worker (once per game folder unless ``force``)."""

        state = getattr(self, "_atmosphere_state", None)
        if state is None:
            state = self._atmosphere_state = {}
        if state.get("reading"):
            return
        root = self._action_chart_root()
        if not force and page.library is not None and state.get("root") == root:
            return
        state["root"] = root
        if not root:
            page.show_load_error("Set the game folder in Browse Archives first.")
            return
        state["reading"] = True
        page.show_loading()
        relay = _AtmosphereRelay(page)
        relay.message.connect(lambda text: isValid(page) and page.loading and page.show_loading(text))

        def _task(log: Callable[[str], None], stop=None) -> AtmosphereLibrary:
            def _say(text: str) -> None:
                log(text)
                relay.message.emit(text)

            _say("Finding the environment presets in the archive tables…")
            located = find_atmosphere_entries(root, stop_event=stop)
            _say(f"Reading {sum(1 for path in located if path.endswith(('.prefab', '.xml')))} preset files…")
            return load_atmosphere_library(located, _read, root=root, stop_event=stop)

        def _failed(message: str) -> None:
            state["reading"] = False
            relay.deleteLater()
            if isValid(page):
                page.show_load_error(message)

        def _done(result: object) -> None:
            if not isinstance(result, AtmosphereLibrary):
                _failed(repr(result))
                return
            state["reading"] = False
            relay.deleteLater()
            if not isValid(page):
                return
            page.set_library(result)
            wanted = state.pop("pending", "")
            if wanted:
                page.select_file(str(wanted))
            self.shell.set_status_message("Atmosphere & Weather (experimental) is ready.")

        run_task_when_shell_idle(
            self.shell, page,
            status_message="Reading the environment presets (Atmosphere & Weather)...",
            task=_task,
            on_complete=_done,
            on_error=_failed,
            on_waiting=lambda: page.show_loading("Waiting for the current background task to finish…"),
            show_archive_progress=True,
            task_accepts_cancel=True,
        )

    def _open_atmosphere_studio(self, path: str = "") -> None:
        """Show Prefabs & World on Atmosphere & Weather, on ``path`` when one is given."""

        shell = self.shell
        container = getattr(shell, "prefabs_world_tab", None)
        activate = getattr(shell, "_activate_tool_key", None)
        if container is None or not callable(activate):
            return

        def _show(workspace) -> None:
            workspace.show_page(ATMOSPHERE_PAGE)
            page = workspace.atmosphere
            if path and not page.select_file(path):
                state = getattr(self, "_atmosphere_state", None)
                if state is not None:
                    state["pending"] = path

        activate(TOOL_KEY)
        when_created = getattr(container, "when_created", None)
        if callable(when_created):
            when_created(_show)
        else:
            _show(container)

    def _open_current_archive_atmosphere(self) -> None:
        entry = self._current_archive_entry()
        path = str(getattr(entry, "path", "") or "")
        self._open_atmosphere_studio(path if catalog.is_atmosphere_path(path) else "")

    def _open_atmosphere_texture(self, path: str) -> None:
        page = getattr(getattr(self, "_prefabs_world_workspace", None), "atmosphere", None)
        library = getattr(page, "library", None)
        entry = library.textures.get(catalog.normalize(path)) if library is not None else None
        textures = getattr(self.shell, "textures", None)
        opener = getattr(textures, "_open_archive_entry_in_texture_editor", None)
        if entry is None or not callable(opener):
            self.shell.set_status_message(f"{path} cannot be opened in the Texture Editor from here.", error=True)
            return
        opener(entry)

    def _show_atmosphere_file_in_browser(self, path: str) -> None:
        activate = getattr(self.shell, "_activate_tool_key", None)
        if callable(activate):
            activate("archive_browser")
        if not self._reveal_archive_path_in_live_catalogue(path):
            self.shell.set_status_message(f"Browse Archives could not show {path}.", error=True)

    def _ask_atmosphere_export(self, page) -> Optional[_ExportPlan]:
        from PySide6.QtWidgets import QCheckBox

        from cdmw.ui.archive_browser.action_chart_export_dialog import SEND_TO_DMM, ActionChartExportDialog

        previous = (getattr(self, "_atmosphere_state", {}) or {}).get("plan")
        details = ActionChartExportDialog(
            title=getattr(previous, "title", "") or "Atmosphere and Weather",
            description="", author=getattr(previous, "author", ""), parent=page,
        )
        details.setWindowTitle(EXPORT_TITLE)
        details.keep_checkbox.setChecked(False)
        details.keep_checkbox.hide()
        zip_box = QCheckBox("Also write a ZIP copy beside the mod folder")
        zip_box.setChecked(bool(getattr(previous, "make_zip", False)))
        details.layout().insertWidget(details.layout().count() - 1, zip_box)
        if not details.exec() or not details.choice:
            return None
        parent = self._choose_action_chart_mod_parent(details.choice, page)
        if parent is None:
            return None
        try:
            mod_destination(parent, details.mod_title)
        except AtmosphereError as exc:
            QMessageBox.warning(page, EXPORT_TITLE, str(exc))
            return None
        plan = _ExportPlan(parent, details.choice == SEND_TO_DMM, details.mod_title, details.mod_author,
                           details.mod_version, details.mod_description, zip_box.isChecked())
        self._atmosphere_state["plan"] = plan
        return plan

    def _export_atmosphere(self, page, edits: AtmosphereEdits) -> None:
        library = page.library
        if library is None:
            return
        plan = self._ask_atmosphere_export(page)
        if plan is None:
            return

        def _task(log: Callable[[str], None], stop=None) -> AtmosphereExportResult:
            log(f"Atmosphere & Weather (experimental): writing {plan.title}")
            return export_atmosphere_mod(library, edits, parent=plan.parent, title=plan.title, author=plan.author,
                                         version=plan.version, description=plan.description,
                                         make_zip=plan.make_zip, on_log=log, stop_event=stop)

        def _failed(message: str) -> None:
            self.shell.set_status_message(f"Atmosphere export failed: {message}", error=True)
            if isValid(page):
                page.set_status(f"Export failed: {message}", error=True)
                QMessageBox.warning(page, EXPORT_TITLE, str(message))

        def _done(result: object) -> None:
            if not isinstance(result, AtmosphereExportResult):
                _failed(repr(result))
                return
            lines = [f"Wrote {result.folder}", f"{len(result.paths)} file(s)."]
            if result.dlc_paths:
                lines.append("Only the DLC ships " + ", ".join(catalog.preset_label(p) for p in result.dlc_paths)
                             + "; without the DLC those edits do nothing.")
            if result.zip_path is not None:
                lines.append(f"ZIP copy: {result.zip_path}")
            lines.append("Enable it in DMM and Mount. Experimental: untested in game." if plan.sent
                         else "Add the folder in DMM and enable it. Experimental: untested in game.")
            self.shell.set_status_message(f"Atmosphere & Weather: wrote {result.folder}")
            if isValid(page):
                page.set_status(lines[0])
                QMessageBox.information(page, "Atmosphere Mod", "\n".join(lines))

        run_task_when_shell_idle(
            self.shell, page,
            status_message=f"Writing the atmosphere mod {plan.title}...",
            task=_task,
            on_complete=_done,
            on_error=_failed,
            show_archive_progress=True,
            task_accepts_cancel=True,
        )

    def _open_atmosphere_mod(self, page) -> None:
        chosen = QFileDialog.getExistingDirectory(page, "Open Atmosphere Mod", "")
        if not chosen:
            return
        try:
            edits, manifest = read_atmosphere_mod(chosen)
        except AtmosphereError as exc:
            QMessageBox.warning(page, "Open Atmosphere Mod", str(exc))
            return
        page.set_edits(edits, f"Opened {manifest.get('title') or Path(chosen).name}: {edits.count()} edit(s).")


def install_atmosphere_command(browser):
    """Register browse.atmosphere_studio so the palette, app.run_command and AI tools reach it."""

    from cdmw.mcp.names import READ
    from cdmw.ui.commands.registry import Command, command_registry

    registry = command_registry()
    if registry is None:
        return None

    def reason() -> str:
        return "" if browser._action_chart_root() else "Set the game folder in Archive Browser first."

    registry.register(Command(COMMAND_ID, COMMAND_LABEL, "browse", lambda: browser._open_atmosphere_studio(),
                              reason, keywords=("weather", "atmosphere", "sky", "fog", "ocean", "post-processing",
                                                "tonemapping", "lighting", "prefabs & world"), effect=READ),
                      replace=True)
    return registry


__all__ = ["ArchiveAtmosphereActionsMixin", "COMMAND_ID", "COMMAND_LABEL", "install_atmosphere_command"]
