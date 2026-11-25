"""The Ship Parts page of the Prefabs & World tab (experimental, untested in game).

Presentation only. The page holds a `ShipRecipe` of overrides on the DLC's shipped ship
parts and shows the catalogue its owner hands it (:meth:`ShipPartsPage.set_catalog`);
reading the archives, the 3D view's mesh, exporting and reopening a mod run in the owner's
worker (``cdmw/ui/archive_browser/ship_parts_actions.py``) through :class:`ShipPartsActions`.
A clone is made in Create New Item (*Clone as New Ship Part...*). Unsaved overrides are
kept as a draft, written on a worker.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from cdmw.domain.ship_parts.catalog import HULLS, SHIP_SLOTS
from cdmw.domain.ship_parts.delivery import EXPERIMENTAL_NOTE
from cdmw.domain.ship_parts.recipe import RecipeError, ShipRecipe
from cdmw.ui.new_item.ship_part_editor import ShipPartEditor

KEY_ROLE = Qt.ItemDataRole.UserRole
MESH_ROLE = Qt.ItemDataRole.UserRole + 1


def _noop(*_args, **_kwargs) -> None:
    return None


@dataclass
class ShipPartsActions:
    """What the page asks its owner to do."""

    reload: Callable[[], None] = _noop
    export: Optional[Callable[[ShipRecipe], None]] = None
    open_mod: Optional[Callable[[], None]] = None
    #: (item key) -> open Create New Item's New ship part on that part.
    clone: Optional[Callable[[int], None]] = None
    #: (part, mesh) -> open a copy in the Mesh Editor.
    open_mesh: Optional[Callable[[object, str], None]] = None
    #: (part, gimmick) -> `(stop_event) -> mesh` for the 3D view, or None.
    preview_source: Optional[Callable[[object, int], object]] = None
    #: (part, gimmick) -> `ShipPreviewScene` for the sub-part list.
    preview_scene: Optional[Callable[[object, int], object]] = None
    draft_path: Optional[Path] = None
    viewport_factory: Optional[Callable[[QWidget], object]] = None


class _DraftSignals(QObject):
    saved = Signal(str)


class _DraftJob(QRunnable):
    def __init__(self, recipe: ShipRecipe, path: Path, signals: _DraftSignals) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._recipe, self._path, self._signals = recipe, path, signals

    def run(self) -> None:
        from cdmw.services.ship_parts_service import save_ship_draft

        try:
            save_ship_draft(self._recipe, self._path)
            self._signals.saved.emit("")
        except Exception as exc:  # noqa: BLE001 - a draft is a help; report, never raise
            self._signals.saved.emit(str(exc))


def _default_viewport(parent: QWidget):
    from cdmw.ui.new_item.item_preview import ItemPreviewFrame

    return ItemPreviewFrame(parent)


class ShipPartsPage(QWidget):
    """The DLC's ship parts by slot and hull, an assembled 3D view and override edits."""

    recipe_changed = Signal()

    def __init__(self, actions: Optional[ShipPartsActions] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("shipPartsPage")
        self.actions = actions or ShipPartsActions()
        self.catalog = None
        self.recipe = ShipRecipe()
        self.loading = False
        self._filling = False
        self._viewport = None
        self._draft_pool = QThreadPool(self)
        self._draft_pool.setMaxThreadCount(1)
        self._draft_signals = _DraftSignals()
        self._draft_signals.saved.connect(self._draft_saved, Qt.ConnectionType.QueuedConnection)

        layout = QVBoxLayout(self)
        header = QHBoxLayout()
        title = QLabel("Ship Parts (Experimental)")
        title.setObjectName("SectionTitle")
        header.addWidget(title)
        header.addStretch(1)
        self.clone_button = QPushButton("Clone as New Ship Part...")
        self.clone_button.setObjectName("shipPartsClone")
        self.clone_button.setToolTip("Copy the chosen part as a new one in Create New Item, with its whole gimmick family.")
        self.clone_button.clicked.connect(self._clone)
        self.open_mod_button = QPushButton("Open Ship Mod...")
        self.open_mod_button.setObjectName("shipPartsOpenMod")
        self.open_mod_button.setToolTip("Continue a ship-part mod CDMW wrote: its recipe is read from manifest.json.")
        self.open_mod_button.clicked.connect(lambda: self.actions.open_mod and self.actions.open_mod())
        self.export_button = QPushButton("Export DMM Mod...")
        self.export_button.setObjectName("shipPartsExport")
        self.export_button.setToolTip("Write the overrides as a DMM mod folder. Ship parts are never .cdmw packages.")
        self.export_button.clicked.connect(self._export)
        from cdmw.ui.saved_work.add_to_project import AddToProjectAction

        self.project_action = AddToProjectAction(self, kind="ship_recipe", studio="ship_parts",
                                                 collect=self._project_recipe)
        self.project_action.status.connect(lambda text, error: self.set_status(text, error=error))
        self.project_button = self.project_action.button
        self.discard_button = QPushButton("Discard All Overrides")
        self.discard_button.setObjectName("shipPartsDiscard")
        self.discard_button.clicked.connect(self._discard_all)
        self.reload_button = QPushButton("Reload")
        self.reload_button.clicked.connect(lambda: self.actions.reload())
        for widget in (self.clone_button, self.open_mod_button, self.project_button, self.export_button,
                       self.discard_button, self.reload_button):
            header.addWidget(widget)
        layout.addLayout(header)
        note = QLabel(EXPERIMENTAL_NOTE)
        note.setObjectName("HintLabel")
        note.setWordWrap(True)
        layout.addWidget(note)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        layout.addWidget(splitter, 1)
        left = QWidget()
        left_layout = QVBoxLayout(left)
        self.slot = QComboBox()
        self.slot.setObjectName("shipPartsSlot")
        self.slot.addItem("Every slot", "")
        for item in SHIP_SLOTS:
            self.slot.addItem(item.label, item.name)
        self.hull = QComboBox()
        self.hull.setObjectName("shipPartsHull")
        self.hull.addItem("Every hull", "")
        for item in HULLS:
            self.hull.addItem(item.label, item.key)
        self.find = QLineEdit()
        self.find.setObjectName("shipPartsFind")
        self.find.setPlaceholderText("Find a ship part")
        for widget in (self.slot, self.hull):
            widget.currentIndexChanged.connect(self._refill)
        self.find.textChanged.connect(self._refill)
        self.parts = QListWidget()
        self.parts.setObjectName("shipPartsList")
        self.parts.currentItemChanged.connect(self._part_chosen)
        for widget in (self.slot, self.hull, self.find):
            left_layout.addWidget(widget)
        left_layout.addWidget(self.parts, 1)
        splitter.addWidget(left)
        middle = QWidget()
        middle_layout = QVBoxLayout(middle)
        self.notes = QLabel("")
        self.notes.setObjectName("shipPartsNotes")
        self.notes.setWordWrap(True)
        middle_layout.addWidget(self.notes)
        self.subparts = QListWidget()
        self.subparts.setObjectName("shipPartsSubParts")
        self.subparts.setMaximumHeight(self.subparts.fontMetrics().height() * 7)
        self.subparts.currentItemChanged.connect(self._subpart_chosen)
        middle_layout.addWidget(self.subparts)
        self._viewport_slot = QVBoxLayout()
        middle_layout.addLayout(self._viewport_slot, 1)
        self.viewport_status = QLabel("")
        self.viewport_status.setObjectName("shipPartsViewportStatus")
        self.viewport_status.setWordWrap(True)
        middle_layout.addWidget(self.viewport_status)
        splitter.addWidget(middle)
        self.editor = ShipPartEditor(self)
        self.editor.changed.connect(self._edited)
        self.editor.variant_changed.connect(lambda _gimmick: self._show_preview())
        self.editor.open_mesh_requested.connect(self._open_mesh)
        splitter.addWidget(self.editor)
        splitter.setStretchFactor(1, 1)
        self.status = QLabel("")
        self.status.setObjectName("shipPartsStatus")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self._update_buttons()

    # ------------------------------------------------------------------ the catalogue

    def show_loading(self, message: str = "Reading the DLC ship parts...") -> None:
        self.loading = True
        self.set_status(message)

    def show_load_error(self, message: str) -> None:
        self.loading = False
        self.set_status(message, error=True)

    def set_catalog(self, catalog) -> None:
        self.loading = False
        self.catalog = catalog
        self.set_status(f"{len(catalog.parts)} DLC ship parts. {catalog.missing_count} texture(s) they name are not in "
                        "the game's archives. The 3D view shows each part's assembled shape without textures.")
        self._refill()
        self._load_draft()

    def set_recipe(self, recipe: ShipRecipe, message: str = "") -> None:
        self.recipe = recipe
        self._part_chosen()
        self._save_draft()
        self._update_buttons()
        if message:
            self.set_status(message)

    def set_status(self, text: str, *, error: bool = False) -> None:
        self.status.setText(str(text))
        self.status.setProperty("severity", "error" if error else "")

    def _refill(self, *_args) -> None:
        if self.catalog is None:
            return
        current = self.current_key()
        self.parts.blockSignals(True)
        self.parts.clear()
        chosen = None
        for part in self.catalog.filtered(str(self.slot.currentData() or ""), str(self.hull.currentData() or ""),
                                          self.find.text()):
            edited = self.recipe.override(part.item_key) is not None
            item = QListWidgetItem(("● " if edited else "") + f"{part.label} · {part.slot} · {', '.join(part.hulls)}")
            item.setData(KEY_ROLE, part.item_key)
            self.parts.addItem(item)
            if part.item_key == current:
                chosen = item
        self.parts.blockSignals(False)
        if chosen is not None:
            self.parts.setCurrentItem(chosen)
        elif self.parts.count():
            self.parts.setCurrentRow(0)

    def select_part(self, item_key: int) -> bool:
        for row in range(self.parts.count()):
            if int(self.parts.item(row).data(KEY_ROLE)) == int(item_key):
                self.parts.setCurrentRow(row)
                return True
        return False

    def current_key(self) -> Optional[int]:
        item = self.parts.currentItem()
        return int(item.data(KEY_ROLE)) if item is not None else None

    def current_part(self):
        key = self.current_key()
        return self.catalog.part(key) if key is not None and self.catalog is not None else None

    def _part_chosen(self, *_args) -> None:
        from cdmw.services.new_item_ship_parts import ship_template_notes

        part = self.current_part()
        if part is None:
            return
        self._filling = True
        try:
            self.editor.set_part(part, self.catalog, self.recipe.override(part.item_key))
        finally:
            self._filling = False
        self.notes.setText("\n".join(ship_template_notes(part)[:-1]))
        self._show_preview()
        self._update_buttons()

    def _subpart_chosen(self, *_args) -> None:
        item = self.subparts.currentItem()
        if item is not None:
            index = self.editor.mesh.findData(str(item.data(MESH_ROLE) or ""))
            if index >= 0:
                self.editor.mesh.setCurrentIndex(index)

    # ------------------------------------------------------------------ 3D view

    def _show_preview(self) -> None:
        part = self.current_part()
        if part is None:
            return
        gimmick = int(self.editor.variant.currentData() or 0)
        self.subparts.clear()
        scene = self.actions.preview_scene(part, gimmick) if self.actions.preview_scene else None
        if scene is not None:
            for label, mesh in scene.selectable():
                item = QListWidgetItem(label)
                item.setData(MESH_ROLE, mesh)
                self.subparts.addItem(item)
            self.viewport_status.setText(" ".join(scene.notes) or "Assembled from the part's prefabs.")
        source = self.actions.preview_source(part, gimmick) if self.actions.preview_source else None
        if source is None:
            return
        if self._viewport is None:
            factory = self.actions.viewport_factory or _default_viewport
            try:
                self._viewport = factory(self)
            except Exception as exc:  # noqa: BLE001 - the 3D view is optional
                self.viewport_status.setText(f"The 3D view is not available here: {exc}")
                return
            failed = getattr(self._viewport, "failed", None)
            if failed is not None:
                failed.connect(lambda message: self.viewport_status.setText(str(message)))
            self._viewport_slot.addWidget(self._viewport, 1)
        self._viewport.show(source, token=("ship", part.item_key, gimmick), framing_key=("ship", part.item_key))

    # ------------------------------------------------------------------ edits

    def _edited(self) -> None:
        if self._filling:
            return
        part = self.current_part()
        if part is None:
            return
        try:
            edit = self.editor.edit(part.item_key)
        except RecipeError as exc:
            self.set_status(str(exc), error=True)
            return
        self.recipe = self.recipe.with_override(edit)
        self.set_status(f"{len(self.recipe.overrides)} part(s) overridden.")
        self._save_draft()
        self._update_buttons()
        self._mark_list()
        self.recipe_changed.emit()

    def _mark_list(self) -> None:
        for row in range(self.parts.count()):
            item = self.parts.item(row)
            key = int(item.data(KEY_ROLE))
            text = item.text().removeprefix("● ")
            item.setText(("● " if self.recipe.override(key) is not None else "") + text)

    def _discard_all(self) -> None:
        self.set_recipe(ShipRecipe(), "Every override was discarded.")
        self._mark_list()

    def _update_buttons(self) -> None:
        has_part = self.current_part() is not None
        edited = not self.recipe.is_empty
        self.clone_button.setEnabled(has_part and self.actions.clone is not None)
        self.export_button.setEnabled(edited and self.actions.export is not None)
        self.project_button.setEnabled(edited)
        self.discard_button.setEnabled(edited)

    def _export(self) -> None:
        if self.recipe.is_empty:
            self.set_status("Nothing is overridden yet.", error=True)
            return
        if self.actions.export is not None:
            self.actions.export(self.recipe)

    def _clone(self) -> None:
        part = self.current_part()
        if part is not None and self.actions.clone is not None:
            self.actions.clone(part.item_key)

    def _open_mesh(self, mesh: str) -> None:
        part = self.current_part()
        if part is not None and mesh and self.actions.open_mesh is not None:
            self.actions.open_mesh(part, mesh)

    def _project_recipe(self):
        """The overrides for Add to Active Project: (component name, prepare on the worker)."""

        from cdmw.services.studio_project_components import ship_component

        if self.recipe.is_empty:
            raise ValueError("Nothing is overridden yet.")
        recipe = self.recipe
        return "Ship part overrides", lambda _stop, title: ship_component(replace(recipe, title=title))

    # ------------------------------------------------------------------ drafts

    def _save_draft(self) -> None:
        path = self.actions.draft_path
        if path is not None:
            self._draft_pool.start(_DraftJob(self.recipe, Path(path), self._draft_signals))

    def flush_draft(self) -> None:
        self._draft_pool.waitForDone(2000)

    def _draft_saved(self, error: str) -> None:
        if error:
            self.set_status(f"The draft could not be saved: {error}", error=True)

    def _load_draft(self) -> None:
        from cdmw.services.ship_parts_service import load_ship_draft

        path = self.actions.draft_path
        if path is None or not self.recipe.is_empty:
            return
        draft = load_ship_draft(path)
        if draft is None:
            return
        known = tuple(edit for edit in draft.overrides if self.catalog is not None and self.catalog.has_part(edit.item_key))
        if known:
            self.recipe = replace(draft, overrides=known, clones=())
            self._mark_list()
            self._part_chosen()
            self._update_buttons()
            self.set_status(f"Restored the unsaved overrides of {len(known)} part(s).")

    def shutdown(self) -> None:
        self.flush_draft()
        self.project_action.request_shutdown()
        viewport, self._viewport = self._viewport, None
        stop = getattr(viewport, "request_shutdown", None)
        if callable(stop):
            stop()

    def iter_shutdown_workers(self):
        viewport = self._viewport
        if viewport is not None and hasattr(viewport, "iter_shutdown_workers"):
            yield from viewport.iter_shutdown_workers()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt
        self.shutdown()
        super().closeEvent(event)


__all__ = ["ShipPartsActions", "ShipPartsPage"]
