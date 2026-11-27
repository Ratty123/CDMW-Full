"""Prefabs & World > Ship Parts: the page's catalogue read, 3D view, exports and handoffs.

The Archive Browser owns the game folder and the shell's utility worker, so it builds the
page (lazily, the first time it is shown) and runs its work: reading the DLC's ship parts
(once per set of archive tables), planning and writing a DMM mod, and reopening a mod
CDMW wrote. *Clone as New Ship Part...* opens Create New Item's New ship part. The game
archives and DMM are only read (experimental, untested in game).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtWidgets import QFileDialog, QMessageBox
from shiboken6 import isValid

COMMAND_ID = "browse.ship_parts"
COMMAND_LABEL = "Ship Parts (Experimental)"
EXPORT_TITLE = "Export Ship Parts Mod (Experimental)"


@dataclass(frozen=True, slots=True)
class _ShipExportPlan:
    parent: Path
    sent: bool
    title: str
    author: str
    version: str
    description: str


class ArchiveShipPartsActionsMixin:
    """Prefabs & World: Ship Parts."""

    def _ship_parts_slot(self):
        """The Ship Parts page, built when first shown; showing it reads the ship parts on the worker."""

        from cdmw.ui.speed_prefabs.hosting import HostedPageSlot

        def provide():
            page = self._build_ship_parts_page()
            shell = getattr(self, "shell", None)
            localizer = getattr(shell, "ui_localizer", None)
            if localizer is not None and localizer.language_code != "en":
                localizer.apply(page)
            return page

        slot = HostedPageSlot(provide, on_shown=lambda: slot.page is not None and self._load_ship_parts(slot.page),
                              object_name="prefabsWorldShipParts")
        self._ship_parts_hosted = slot
        return slot

    def _build_ship_parts_page(self):
        from cdmw.ui.new_item.ship_parts_page import ShipPartsActions, ShipPartsPage

        self._ship_parts_state = {}
        actions = ShipPartsActions(draft_path=self._ship_parts_draft_path())
        page = ShipPartsPage(actions)
        actions.reload = lambda: self._load_ship_parts(page, force=True)
        actions.export = lambda recipe: self._export_ship_parts(page, recipe)
        actions.open_mod = lambda: self._open_ship_parts_mod(page)
        actions.clone = self._clone_ship_part
        actions.open_mesh = lambda part, mesh: self._open_ship_part_mesh(page, part, mesh)
        actions.preview_source = self._ship_parts_preview_source
        actions.preview_scene = self._ship_parts_preview_scene
        self._ship_parts_page = page
        return page

    def _ship_parts_draft_path(self) -> Optional[Path]:
        shell = getattr(self, "shell", None)
        settings_path = getattr(shell, "settings_file_path", None)
        if settings_path is None:
            return None
        return Path(settings_path).parent / "drafts" / "ship_parts_draft.json"

    def _ship_parts_ready(self):
        state = getattr(self, "_ship_parts_state", None) or {}
        return state.get("ready")

    def _load_ship_parts(self, page, *, force: bool = False) -> None:
        """Read every DLC ship part and its gimmick graph on the worker (once per game folder unless `force`)."""

        from cdmw.services.ship_parts_service import ShipCatalog, open_ship_catalog
        from cdmw.ui.archive_browser.shell_idle import run_task_when_shell_idle

        state = getattr(self, "_ship_parts_state", None)
        if state is None:
            state = self._ship_parts_state = {}
        if state.get("reading"):
            return
        root = self._action_chart_root()
        if not force and page.catalog is not None and state.get("root") == root:
            return
        state["root"] = root
        if not root:
            page.show_load_error("Set the game folder in Browse Archives first.")
            return
        state["reading"] = True
        page.show_loading()

        def _task(log: Callable[[str], None], stop=None):
            return open_ship_catalog(root, stop_event=stop, on_progress=log)

        def _failed(message: str) -> None:
            state["reading"] = False
            if isValid(page):
                page.show_load_error(message)

        def _done(result: object) -> None:
            state["reading"] = False
            if not (isinstance(result, tuple) and len(result) == 2 and isinstance(result[1], ShipCatalog)):
                _failed(repr(result))
                return
            state["ready"] = result
            if isValid(page):
                page.set_catalog(result[1])
                wanted = state.pop("pending", None)
                if wanted:
                    page.select_part(int(wanted))
            self.shell.set_status_message("Ship Parts (experimental) is ready.")

        run_task_when_shell_idle(
            self.shell, page, status_message="Reading the DLC ship parts (Ship Parts)...", task=_task,
            on_complete=_done, on_error=_failed,
            on_waiting=lambda: page.show_loading("Waiting for the current background task to finish…"),
            show_archive_progress=True, task_accepts_cancel=True,
        )

    def _ship_parts_preview_source(self, part, gimmick: int = 0):
        ready = self._ship_parts_ready()
        if ready is None:
            return None
        from cdmw.services.new_item_ship_parts import ship_preview_source

        return ship_preview_source(part, ready[0].read_or_none, gimmick=gimmick, has=ready[0].has)

    def _ship_parts_preview_scene(self, part, gimmick: int = 0):
        """The sub-part list of the 3D view: the prefab graph CDMW already holds, with existence
        checks only, so it reads nothing on the UI thread."""

        ready = self._ship_parts_ready()
        if ready is None:
            return None
        from cdmw.services.new_item_ship_parts import ShipTemplateError, assembled_preview_scene

        try:
            return assembled_preview_scene(part, ready[0].has, gimmick=gimmick)
        except ShipTemplateError:
            return None

    def _open_ship_parts_studio(self, item_key: Optional[int] = None, *, mode: str = "override") -> None:
        """Show Create New Item > Ship Parts, on `item_key` when given."""

        from cdmw.ui.shell.lazy_tool_tab import LazyToolTab

        shell = self.shell
        container = getattr(shell, "new_item_studio_tab", None)
        activate = getattr(shell, "_activate_tool_widget", None)
        if container is None or not callable(activate):
            activate_key = getattr(shell, "_activate_tool_key", None)
            if callable(activate_key):
                activate_key("new_item_studio")
            container = (getattr(shell, "_tool_widgets_by_key", None) or {}).get("new_item_studio")
        if container is None:
            return

        def _show(widget) -> None:
            opener = getattr(widget, "open_ship_parts", None)
            if callable(opener):
                opener(int(item_key) if item_key is not None else None, mode=mode)
                return
            fallback = getattr(widget, "open_new_ship_part", None)
            if callable(fallback):
                fallback(int(item_key) if item_key is not None else None)

        if callable(activate):
            activate(container)
        if isinstance(container, LazyToolTab):
            container.when_created(_show)
            container.request_widget()
        else:
            _show(container)

    def _clone_ship_part(self, item_key: int) -> None:
        """Clone as New Ship Part...: Create New Item's New ship part on this part."""

        from cdmw.ui.shell.lazy_tool_tab import LazyToolTab

        shell = self.shell
        container = getattr(shell, "new_item_studio_tab", None)
        activate = getattr(shell, "_activate_tool_widget", None)
        if container is None or not callable(activate):
            shell.set_status_message("Create New Item is not available.", error=True)
            return

        def apply(widget) -> None:
            opener = getattr(widget, "open_new_ship_part", None)
            if callable(opener):
                opener(int(item_key))

        activate(container)
        if isinstance(container, LazyToolTab):
            container.when_created(apply)
            container.request_widget()
        else:
            apply(container)

    def _open_ship_part_mesh(self, page, part, mesh: str) -> None:
        """Write a copy of one mesh (and its material file) and open it in the Mesh Editor."""

        from cdmw.app.app_folder import workspace_temp_folder
        from cdmw.services.new_item_ship_parts import write_mesh_for_editing
        from cdmw.ui.archive_browser.shell_idle import run_task_when_shell_idle

        ready = self._ship_parts_ready()
        if ready is None:
            return
        folder = workspace_temp_folder() / "ship-parts" / str(part.item_key)
        read = ready[0].read_or_none

        def _failed(message: str) -> None:
            if isValid(page):
                page.set_status(f"The mesh could not be prepared: {message}", error=True)

        def _done(result: object) -> None:
            if isValid(page) and isinstance(result, Path):
                self._open_written_ship_mesh(page, result)

        run_task_when_shell_idle(self.shell, page, status_message="Preparing the ship part's mesh for the Mesh Editor...",
                                 task=lambda _log, _stop=None: write_mesh_for_editing(part, mesh, read, folder),
                                 on_complete=_done, on_error=_failed, show_archive_progress=False,
                                 task_accepts_cancel=True)

    def _open_written_ship_mesh(self, page, target: Path) -> None:
        shell = self.shell
        container = getattr(shell, "mesh_editor_tab", None)
        ensure = getattr(container, "ensure_widget", None)
        activate = getattr(shell, "_activate_tool_key", None)
        widget = ensure() if callable(ensure) else None
        opener = getattr(widget, "open_mesh_file_session_async", None)
        if callable(activate) and callable(opener):
            activate("mesh_editor")
            opener(target)
            page.set_status(f"Opened {target.name} in the Mesh Editor. Export the edited mesh, then choose it as the "
                            "replacement mesh.")
        else:
            page.set_status(f"Wrote {target} for editing; open it in the Mesh Editor.")

    def _ask_ship_parts_export(self, page) -> Optional[_ShipExportPlan]:
        from cdmw.services.ship_parts_service import ShipPartsError, mod_destination
        from cdmw.ui.archive_browser.action_chart_export_dialog import SEND_TO_DMM, ActionChartExportDialog

        previous = (getattr(self, "_ship_parts_state", {}) or {}).get("plan")
        details = ActionChartExportDialog(title=getattr(previous, "title", "") or "Ship Parts", description="",
                                          author=getattr(previous, "author", ""), parent=page)
        details.setWindowTitle(EXPORT_TITLE)
        details.keep_checkbox.setChecked(False)
        details.keep_checkbox.hide()
        if not details.exec() or not details.choice:
            return None
        parent = self._choose_action_chart_mod_parent(details.choice, page)
        if parent is None:
            return None
        try:
            mod_destination(parent, details.mod_title)
        except ShipPartsError as exc:
            QMessageBox.warning(page, EXPORT_TITLE, str(exc))
            return None
        plan = _ShipExportPlan(Path(parent), details.choice == SEND_TO_DMM, details.mod_title, details.mod_author,
                               details.mod_version, details.mod_description)
        self._ship_parts_state["plan"] = plan
        return plan

    def _export_ship_parts(self, page, recipe) -> None:
        from cdmw.services.ship_parts_service import ShipExportResult, export_ship_mod, plan_ship_mod
        from cdmw.ui.archive_browser.shell_idle import run_task_when_shell_idle

        ready = self._ship_parts_ready()
        if ready is None:
            return
        plan = self._ask_ship_parts_export(page)
        if plan is None:
            return
        source, catalog = ready
        earlier = dict((getattr(self, "_ship_parts_state", {}) or {}).get("clones") or {})

        def _task(log: Callable[[str], None], stop=None):
            log(f"Ship Parts (experimental): writing {plan.title}")
            built = plan_ship_mod(source, catalog, recipe, earlier_clones=earlier, stop_event=stop)
            return export_ship_mod(built, source, parent=plan.parent, title=plan.title, author=plan.author,
                                   version=plan.version, description=plan.description, on_log=log, stop_event=stop)

        def _failed(message: str) -> None:
            self.shell.set_status_message(f"Ship parts export failed: {message}", error=True)
            if isValid(page):
                page.set_status(f"Export failed: {message}", error=True)
                QMessageBox.warning(page, EXPORT_TITLE, str(message))

        def _done(result: object) -> None:
            if not isinstance(result, ShipExportResult):
                _failed(repr(result))
                return
            lines = [f"Wrote {result.folder}", f"{len(result.paths)} file(s)."]
            if result.operations_file is not None:
                lines.append(f"Shop lines: {result.operations_file.name}")
            lines.append("Enable it in DMM and Mount. Experimental: untested in game." if plan.sent
                         else "Add the folder in DMM and enable it. Experimental: untested in game.")
            self.shell.set_status_message(f"Ship Parts: wrote {result.folder}")
            if isValid(page):
                page.set_status(lines[0])
                QMessageBox.information(page, "Ship Parts Mod", "\n".join(lines))

        run_task_when_shell_idle(self.shell, page, status_message=f"Writing the ship-part mod {plan.title}...",
                                 task=_task, on_complete=_done, on_error=_failed, show_archive_progress=True,
                                 task_accepts_cancel=True)

    def _open_ship_parts_mod(self, page) -> None:
        from cdmw.services.ship_parts_service import ShipPartsError, read_ship_mod

        chosen = QFileDialog.getExistingDirectory(page, "Open Ship Parts Mod", "")
        if not chosen:
            return
        try:
            recipe, manifest = read_ship_mod(chosen)
        except ShipPartsError as exc:
            QMessageBox.warning(page, "Open Ship Parts Mod", str(exc))
            return
        state = getattr(self, "_ship_parts_state", None)
        if state is not None:
            state["clones"] = dict(manifest.get("clones") or {})
        page.set_recipe(recipe, f"Opened {manifest.get('title') or Path(chosen).name}: {len(recipe.overrides)} "
                                f"override(s), {len(recipe.clones)} new part(s).")


def install_ship_parts_command(browser):
    """Register browse.ship_parts so the palette, app.run_command and AI tools reach the page."""

    from cdmw.mcp.names import READ
    from cdmw.ui.commands.registry import Command, command_registry

    registry = command_registry()
    if registry is None:
        return None

    def reason() -> str:
        return "" if browser._action_chart_root() else "Set the game folder in Archive Browser first."

    registry.register(Command(COMMAND_ID, COMMAND_LABEL, "browse", lambda: browser._open_ship_parts_studio(), reason,
                              keywords=("ship", "sail", "figurehead", "cannon", "stern", "boat", "dlc",
                                        "create new item"), effect=READ), replace=True)
    return registry


__all__ = ["ArchiveShipPartsActionsMixin", "COMMAND_ID", "COMMAND_LABEL", "install_ship_parts_command"]
