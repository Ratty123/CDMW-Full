"""The UI & HUD Studio tab (Authoring, experimental).

The workspace owns one `HudRecipe`, the declarative list of edits every page adds to,
and the background runner every page uses. Opening the tab starts a worker that
indexes only the game's UI files and parses the stylesheets Quick-Tweaks needs; pages
show a waiting note until it finishes. Every change is saved as a local draft after a
short pause, so edits survive a restart. Every recipe change is one Undo step
(Ctrl+Z / Ctrl+Y, or the header buttons), shared by every page.

Nothing here writes to the game or to DMM's folder except an explicit export the user
starts, which `cdmw.services.ui_hud_export` writes as a new mod folder. Strings are
plain English literals; the shell's localizer translates them where catalogues exist.
"""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Callable, Iterable, Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from cdmw.domain.ui_hud.css_delta import CssEdit
from cdmw.domain.ui_hud.css_document import CssDocument
from cdmw.domain.ui_hud.quick_tweaks import (
    PRESETS,
    all_target_files,
    preset_edits,
    preset_tweak_data,
)
from cdmw.domain.ui_hud.recipe import HudRecipe, RecipeError
from cdmw.workers.ui_hud_workers import UiHudTaskRunner

TOOL_KEY = "ui_hud_studio"
TOOL_LABEL = "UI & HUD Studio"
DRAFT_DELAY_MS = 800
HISTORY_LIMIT = 200
#: Slider and spinbox ticks on one control within this window are one Undo step.
COALESCE_S = 1.5


class UiHudStudioWorkspace(QWidget):
    """Lazy Authoring tab; see the module docstring. Emits `recipe_changed` after each edit."""

    recipe_changed = Signal()
    index_ready = Signal()
    open_in_texture_editor_requested = Signal(str, object)

    def __init__(
        self,
        *,
        game_root: Callable[[], str] = lambda: "",
        dmm_folder: Callable[[], str] = lambda: "",
        index_loader: Optional[Callable[[str, threading.Event], object]] = None,
        draft_file: Optional[Path] = None,
        autoload: bool = True,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName(TOOL_KEY)
        self._game_root = game_root
        self._dmm_folder = dmm_folder
        self._index_loader = index_loader
        self._draft_file = draft_file
        self.index = None
        self.documents: dict[str, CssDocument] = {}
        self.recipe = HudRecipe()
        self._undo: list[HudRecipe] = []
        self._redo: list[HudRecipe] = []
        self._coalesce: tuple[str, float] = ("", 0.0)
        self.opened_mod: Optional[Path] = None
        self._callbacks: dict[str, tuple[int, Callable, Optional[Callable]]] = {}
        self._closing = False
        self.runner = UiHudTaskRunner(self)
        self.runner.finished.connect(self._on_task_finished)
        self.runner.failed.connect(self._on_task_failed)
        self._draft_timer = QTimer(self)
        self._draft_timer.setSingleShot(True)
        self._draft_timer.setInterval(DRAFT_DELAY_MS)
        self._draft_timer.timeout.connect(self.save_draft_now)
        self._build()
        self._recover_draft()
        if autoload:
            QTimer.singleShot(0, self.load_index)

    # --- layout ----------------------------------------------------------------------

    def _build(self) -> None:
        from cdmw.ui.ui_hud_studio.edits_page import EditsPage
        from cdmw.ui.ui_hud_studio.export_page import ExportPage
        from cdmw.ui.ui_hud_studio.merger_page import MergerPage
        from cdmw.ui.ui_hud_studio.quick_tweaks_page import QuickTweaksPage
        from cdmw.ui.ui_hud_studio.resources_page import AtlasPage, FontsCursorsPage
        from cdmw.ui.ui_hud_studio.stylesheet_page import StylesheetPage

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        header = QHBoxLayout()
        title = QLabel("UI & HUD Studio")
        title.setObjectName("uiHudStudioTitle")
        font = title.font()
        font.setBold(True)
        font.setPointSizeF(font.pointSizeF() * 1.2)
        title.setFont(font)
        header.addWidget(title)
        badge = QLabel("Experimental: edits are untested in game")
        badge.setObjectName("uiHudExperimentalBadge")
        badge.setStyleSheet("QLabel { border: 1px solid palette(mid); border-radius: 4px; padding: 1px 6px; }")
        header.addWidget(badge)
        header.addStretch(1)
        self.start_from_button = QToolButton()
        self.start_from_button.setObjectName("uiHudStartFrom")
        self.start_from_button.setText("Start from...")
        self.start_from_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.start_from_button)
        for preset in PRESETS:
            action = menu.addAction(f"{preset.label} (experimental)")
            action.setToolTip(preset.description)
            action.setData(preset.id)
            action.triggered.connect(lambda _checked=False, preset_id=preset.id: self.start_from(preset_id))
        menu.addSeparator()
        menu.addAction("Empty recipe").triggered.connect(self.clear_recipe)
        self.start_from_button.setMenu(menu)
        header.addWidget(self.start_from_button)
        self.undo_button = QPushButton("Undo")
        self.undo_button.setObjectName("uiHudUndo")
        self.undo_button.clicked.connect(self.undo)
        self.redo_button = QPushButton("Redo")
        self.redo_button.setObjectName("uiHudRedo")
        self.redo_button.clicked.connect(self.redo)
        for button in (self.undo_button, self.redo_button):
            button.setEnabled(False)
            header.addWidget(button)
        for sequence, slot in ((QKeySequence.StandardKey.Undo, self.undo), (QKeySequence.StandardKey.Redo, self.redo)):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(slot)
        for label, slot, name in (
            ("Open recipe...", self.open_recipe_dialog, "uiHudOpenRecipe"),
            ("Save recipe...", self.save_recipe_dialog, "uiHudSaveRecipe"),
            ("Reopen mod...", self.reopen_mod_dialog, "uiHudReopenMod"),
            ("Rebase onto current game files", self.rebase_current, "uiHudRebase"),
        ):
            button = QPushButton(label)
            button.setObjectName(name)
            button.clicked.connect(slot)
            header.addWidget(button)
        layout.addLayout(header)
        self.banner = QLabel("")
        self.banner.setObjectName("uiHudBanner")
        self.banner.setWordWrap(True)
        self.banner.hide()
        banner_row = QHBoxLayout()
        banner_row.addWidget(self.banner, 1)
        self.discard_draft_button = QPushButton("Discard recovered edits")
        self.discard_draft_button.setObjectName("uiHudDiscardDraft")
        self.discard_draft_button.clicked.connect(self.clear_recipe)
        self.discard_draft_button.hide()
        banner_row.addWidget(self.discard_draft_button)
        layout.addLayout(banner_row)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("uiHudPages")
        self.quick_tweaks = QuickTweaksPage(self)
        self.stylesheets = StylesheetPage(self)
        self.edits_page = EditsPage(self)
        self.merger = MergerPage(self)
        self.fonts = FontsCursorsPage(self)
        self.atlases = AtlasPage(self)
        self.export_page = ExportPage(self)
        self.tabs.addTab(self.quick_tweaks, "Quick Tweaks")
        self.tabs.addTab(self.stylesheets, "Stylesheets")
        self.tabs.addTab(self.edits_page, "All Edits")
        self.tabs.addTab(self.merger, "DMM HUD Mod Merger")
        self.tabs.addTab(self.fonts, "Fonts & Cursors")
        self.tabs.addTab(self.atlases, "Sprite Atlases")
        self.extra_pages: dict[str, QWidget] = {}
        self._add_optional_pages()
        self.tabs.addTab(self.export_page, "Export")
        layout.addWidget(self.tabs, 1)
        self.status = QLabel("Reading the game's UI files...")
        self.status.setObjectName("uiHudStatus")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

    def _add_optional_pages(self) -> None:
        from cdmw.ui.ui_hud_studio.dom_page import DomTreePage
        from cdmw.ui.ui_hud_studio.hud_canvas import HudCanvasPage

        for page, title, key in ((DomTreePage(self), "Layouts (.uibinary)", "dom"),
                                 (HudCanvasPage(self), "HUD Canvas", "canvas")):
            self.extra_pages[key] = page
            self.tabs.addTab(page, title)

    def pages(self) -> Iterable[QWidget]:
        yield from (self.quick_tweaks, self.stylesheets, self.edits_page, self.merger, self.fonts, self.atlases)
        yield from self.extra_pages.values()
        yield self.export_page

    def set_status(self, text: str, *, error: bool = False) -> None:
        if not isValid(self.status):
            return
        self.status.setText(str(text))
        self.status.setProperty("error", bool(error))
        self.status.setStyleSheet("color: #d14d45;" if error else "")

    # --- background work ---------------------------------------------------------------

    def run(self, channel: str, fn: Callable[[threading.Event], object], done: Callable[[object], None],
            failed: Optional[Callable[[str], None]] = None) -> int:
        """Run `fn(stop_event)` off the UI thread; `done`/`failed` run here, for the latest request only."""

        if self._closing:
            return 0
        request = self.runner.submit(channel, fn)
        self._callbacks[channel] = (request, done, failed)
        return request

    def _on_task_finished(self, channel: str, result: object) -> None:
        entry = self._callbacks.pop(channel, None)
        if entry is None or self._closing:
            return
        entry[1](result)

    def _on_task_failed(self, channel: str, message: str) -> None:
        entry = self._callbacks.pop(channel, None)
        if entry is None or self._closing:
            return
        if entry[2] is not None:
            entry[2](message)
        else:
            self.set_status(message, error=True)

    def shutdown(self) -> None:
        """Nonblocking: cancel every task and stop delivering results."""

        self._closing = True
        if self._draft_timer.isActive():
            self._draft_timer.stop()
            self.save_draft_now()
        self._callbacks.clear()
        self.runner.shutdown()
        action = getattr(getattr(self, "export_page", None), "project_action", None)
        if action is not None:
            action.request_shutdown()

    def request_shutdown(self) -> None:
        """The shell's close hook (`close_controller.WORKER_TAB_NAMES`)."""

        self.shutdown()

    def iter_shutdown_workers(self):
        """No QThreads: the pool's tasks check their stop events and end on their own."""

        return iter(())

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt name
        self.shutdown()
        super().closeEvent(event)

    # --- index ---------------------------------------------------------------------------

    def load_index(self) -> None:
        root = str(self._game_root() or "").strip()
        loader = self._index_loader
        if loader is None and not root:
            self.set_status("Set the game folder in Browse Archives first, then open this tab again.", error=True)
            return
        self.set_status("Reading the game's UI files...")

        def task(stop: threading.Event):
            if loader is not None:
                index = loader(root, stop)
            else:
                from cdmw.services.ui_hud_index import scan_ui_index

                index = scan_ui_index(root, stop_event=stop)
            from cdmw.core.ui_css_patch import parse_css_bytes

            documents = {}
            for path in all_target_files():
                if stop.is_set():
                    break
                data = index.try_read(path) if hasattr(index, "try_read") else index.read(path)
                if data is not None:
                    try:
                        documents[path] = parse_css_bytes(data)
                    except ValueError:
                        pass
            return index, documents

        self.run("index", task, self._index_loaded, self._index_failed)

    def _index_loaded(self, result: object) -> None:
        self.index, self.documents = result  # type: ignore[misc]
        count = len(self.index.css_paths)
        self.set_status(f"Ready: {count} stylesheets, {len(self.index.uibinary_paths)} layouts, "
                        f"{len(self.index.font_paths)} fonts and {len(self.index.atlas_paths)} sprite atlases "
                        "in the game's UI files.")
        for page in self.pages():
            on_ready = getattr(page, "on_index_ready", None)
            if callable(on_ready):
                on_ready()
        self.index_ready.emit()

    def _index_failed(self, message: str) -> None:
        self.set_status(f"Could not read the game's UI files: {message}", error=True)

    def document(self, path: str) -> Optional[CssDocument]:
        """A parsed shipped stylesheet (cached; small files are parsed on demand)."""

        found = self.documents.get(path)
        if found is None and self.index is not None and self.index.has(path):
            from cdmw.core.ui_css_patch import parse_css_bytes

            try:
                found = parse_css_bytes(self.index.read(path))
            except (ValueError, OSError):
                return None
            self.documents[path] = found
        return found

    # --- recipe ------------------------------------------------------------------------

    def set_recipe(self, recipe: HudRecipe, *, note: str = "") -> None:
        self._commit(recipe, replaced=True)
        if note:
            self.set_status(note)

    def _commit(self, recipe: HudRecipe, *, replaced: bool = False, record: bool = True,
                coalesce: str = "") -> None:
        """The one place the recipe changes: records an Undo step, tells the pages, saves a draft.

        Commits with the same `coalesce` key within `COALESCE_S` seconds of each other (a slider
        being dragged) extend the last Undo step instead of adding one per tick."""

        now = time.monotonic()
        merge = bool(coalesce) and self._coalesce[0] == coalesce and now - self._coalesce[1] < COALESCE_S             and bool(self._undo) and not self._redo
        self._coalesce = (coalesce, now) if coalesce else ("", 0.0)
        if record and recipe != self.recipe and not merge:
            self._undo.append(self.recipe)
            del self._undo[:-HISTORY_LIMIT]
            self._redo.clear()
        self.recipe = recipe
        if replaced:
            self._notify_replaced()
        self._changed()

    def _notify_replaced(self) -> None:
        for page in self.pages():
            on_recipe = getattr(page, "on_recipe_replaced", None)
            if callable(on_recipe):
                on_recipe()

    def undo(self) -> bool:
        if not self._undo:
            return False
        self._redo.append(self.recipe)
        self._commit(self._undo.pop(), replaced=True, record=False)
        self.set_status("Undid the last change.")
        return True

    def redo(self) -> bool:
        if not self._redo:
            return False
        self._undo.append(self.recipe)
        self._commit(self._redo.pop(), replaced=True, record=False)
        self.set_status("Redid the change.")
        return True

    def replace_css(self, keys: set, edits: Iterable[CssEdit], *, tweak_key: str = "",
                    tweak_data: Optional[dict] = None, coalesce: bool = False) -> None:
        """Drop the recipe's edits whose (file, path, property) is in `keys`, then add `edits`."""

        kept = [edit for edit in self.recipe.css if (edit.file, edit.path, edit.property) not in keys]
        recipe = self.recipe.with_css(kept + list(edits))
        if tweak_key:
            tweaks = dict(recipe.tweaks)
            if tweak_data:
                tweaks[tweak_key] = dict(tweak_data)
            else:
                tweaks.pop(tweak_key, None)
            recipe = replace(recipe, tweaks=tweaks)
        self._commit(recipe, coalesce=f"tweak:{tweak_key}" if coalesce and tweak_key else "")

    def add_css(self, edits: Iterable[CssEdit]) -> None:
        self._commit(self.recipe.with_css(list(self.recipe.css) + list(edits)))

    def remove_css(self, edits: Iterable[CssEdit]) -> None:
        drop = {edit.key for edit in edits}
        self._commit(self.recipe.with_css([edit for edit in self.recipe.css if edit.key not in drop]))

    def add_dom(self, edits) -> None:
        self._commit(self.recipe.with_dom(list(self.recipe.dom) + list(edits)))

    def remove_dom(self, edits) -> None:
        drop = {edit.edit_key for edit in edits}
        self._commit(self.recipe.with_dom([edit for edit in self.recipe.dom if edit.edit_key not in drop]))

    def update_recipe(self, recipe: HudRecipe) -> None:
        self._commit(recipe)

    def _changed(self) -> None:
        if isValid(self.undo_button):
            self.undo_button.setEnabled(bool(self._undo))
            self.redo_button.setEnabled(bool(self._redo))
        self.recipe_changed.emit()
        if not self._closing:
            self._draft_timer.start()

    def clear_recipe(self) -> None:
        self.opened_mod = None
        self.banner.hide()
        self.discard_draft_button.hide()
        self.set_recipe(HudRecipe(), note="Started an empty recipe.")

    def start_from(self, preset_id: str, *, confirm: bool = True) -> bool:
        """Replace the recipe with a preset (one Undo step); asks first when edits exist and `confirm`."""

        from cdmw.domain.ui_hud.quick_tweaks import preset_by_id

        preset = preset_by_id(preset_id)
        if preset is None:
            return False
        if self.index is None:
            self.set_status("Wait until the game's UI files are read, then choose a starting point.", error=True)
            return False
        if confirm and not self.recipe.empty and not self._confirm(
                "Start from a preset", f"Replace your current edits with \"{preset.label}\"?"):
            return False
        edits = preset_edits(preset, self.document)
        recipe = HudRecipe(css=tuple(edits), title=preset.label, description=preset.description, preset=preset.id,
                           tweaks=preset_tweak_data(preset))
        self.opened_mod = None
        self.set_recipe(recipe, note=f"Started from \"{preset.label}\" (experimental, untested in game).")
        return True

    def _confirm(self, title: str, text: str) -> bool:
        answer = QMessageBox.question(self, title, text, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        return answer == QMessageBox.StandardButton.Yes

    # --- drafts --------------------------------------------------------------------------

    def save_draft_now(self) -> None:
        from cdmw.services.ui_hud_export import save_draft

        try:
            save_draft(self.recipe, self._draft_file)
        except OSError as exc:
            self.set_status(f"Could not save the draft: {exc}", error=True)

    def _recover_draft(self) -> None:
        from cdmw.services.ui_hud_export import load_draft

        recipe = load_draft(self._draft_file)
        if recipe is None or (recipe.empty and not recipe.tweaks):
            return
        self.recipe = recipe
        self._notify_replaced()
        self.banner.setText(f"Recovered {len(recipe.css)} stylesheet edit(s), {len(recipe.dom)} layout edit(s) and "
                            f"{len(recipe.replacements)} replacement(s) from your last session.")
        self.banner.show()
        self.discard_draft_button.show()

    # --- recipe files and mods -----------------------------------------------------------------

    def open_recipe_dialog(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(self, "Open HUD recipe", "", "HUD recipe (*.json)")
        if path:
            self.open_recipe_file(Path(path))

    def open_recipe_file(self, path: Path) -> bool:
        try:
            recipe = HudRecipe.from_json(Path(path).read_text(encoding="utf-8-sig"))
        except (OSError, RecipeError) as exc:
            self.set_status(f"Could not open {Path(path).name}: {exc}", error=True)
            return False
        self.opened_mod = None
        self.set_recipe(recipe, note=f"Opened the recipe {Path(path).name}.")
        return True

    def save_recipe_dialog(self) -> None:
        path, _filter = QFileDialog.getSaveFileName(self, "Save HUD recipe", "hud-recipe.json", "HUD recipe (*.json)")
        if path:
            self.save_recipe_file(Path(path))

    def save_recipe_file(self, path: Path) -> bool:
        from cdmw.core.atomic_file import atomic_write_text

        try:
            atomic_write_text(Path(path), self.recipe.to_json())
        except OSError as exc:
            self.set_status(f"Could not save the recipe: {exc}", error=True)
            return False
        self.set_status(f"Saved the recipe to {path}.")
        return True

    def reopen_mod_dialog(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Reopen a HUD mod folder")
        if folder:
            self.reopen_mod(Path(folder))

    def reopen_mod(self, folder: Path) -> None:
        from cdmw.services.ui_hud_export import HudExportError, is_hud_mod, read_hud_mod, recipe_from_loose_mod

        if is_hud_mod(folder):
            try:
                recipe = read_hud_mod(folder)
            except HudExportError as exc:
                self.set_status(str(exc), error=True)
                return
            self.opened_mod = Path(folder)
            self.set_recipe(recipe, note=f"Reopened {Path(folder).name}. Export it again under the same name to "
                                         "update it, or rebase it after a game patch.")
            return
        if self.index is None:
            self.set_status("Wait until the game's UI files are read.", error=True)
            return
        index = self.index

        def task(_stop):
            return recipe_from_loose_mod(folder, index)

        def done(recipe: object) -> None:
            self.opened_mod = None
            self.set_recipe(recipe, note=f"Read {Path(folder).name}'s stylesheet changes as edits "
                                         "(that mod itself is not changed).")

        self.run("reopen", task, done, lambda message: self.set_status(message, error=True))

    def rebase_current(self) -> None:
        from cdmw.services.ui_hud_export import rebase_hud_mod

        if self.index is None or self.recipe.empty:
            self.set_status("Open a recipe or reopen a mod first; rebasing rebuilds its edits on the current game "
                            "files.", error=True)
            return
        recipe, index = self.recipe, self.index

        def task(stop):
            return rebase_hud_mod(recipe, index, stop_event=stop)

        def done(report: object) -> None:
            self.last_rebase = report
            lines = report.lines()  # type: ignore[attr-defined]
            self.update_recipe(replace(self.recipe, base=dict(report.build.base)))  # type: ignore[attr-defined]
            self.set_status("Rebased onto the current game files. " + " ".join(lines[:3]))
            self.export_page.show_report(lines)

        self.run("rebase", task, done, lambda message: self.set_status(f"Rebase failed: {message}", error=True))

    # --- shell hooks -----------------------------------------------------------------------

    def focus_game_path(self, path: str) -> None:
        """Open the page that owns `path` (Browse Archives' right-click jump)."""

        from cdmw.services.ui_hud_index import normalize

        path = normalize(path)
        if path.endswith(".css"):
            self.tabs.setCurrentWidget(self.stylesheets)
            self.stylesheets.select_file(path)
        elif path.endswith((".ttf", ".otf", ".ani")):
            self.tabs.setCurrentWidget(self.fonts)
        elif path.startswith("ui/xml/texture/") and path.endswith(".xml"):
            self.tabs.setCurrentWidget(self.atlases)
            self.atlases.select_atlas(path)
        elif path.endswith((".uibinary", ".html", ".thtml")) and "dom" in self.extra_pages:
            self.tabs.setCurrentWidget(self.extra_pages["dom"])
            select = getattr(self.extra_pages["dom"], "select_file", None)
            if callable(select):
                select(path)


__all__ = ["TOOL_KEY", "TOOL_LABEL", "UiHudStudioWorkspace"]
