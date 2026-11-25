"""Create New Item's New ship part...: a DLC ship part copied as a new one, with its whole gimmick family.

The dialog lists the game's ship parts (by slot and hull), shows the chosen one assembled
in 3D (its root and every child prefab at its place; the root alone when a child cannot
be read), takes a name and the edits of :class:`ShipPartEditor`, and builds a DMM mod
folder through the controller's `ship_parts` lane. A ship part never becomes a `.cdmw`
item package. Experimental: none of this has been loaded by the game.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from cdmw.domain.ship_parts.catalog import HULLS, SHIP_SLOTS
from cdmw.domain.ship_parts.delivery import EXPERIMENTAL_NOTE
from cdmw.domain.ship_parts.recipe import RecipeError
from cdmw.ui.new_item.ship_part_editor import ShipPartEditor

KEY_ROLE = Qt.ItemDataRole.UserRole


def _default_viewport(parent: QWidget):
    from cdmw.ui.new_item.item_preview import ItemPreviewFrame

    return ItemPreviewFrame(parent)


class ShipPartDialog(QDialog):
    """Choose a shipped ship part, edit the copy, Build DMM mod."""

    def __init__(self, controller, parent: Optional[QWidget] = None, *,
                 viewport_factory: Optional[Callable[[QWidget], object]] = None,
                 open_mesh_file: Optional[Callable[[Path], bool]] = None,
                 choose_folder: Optional[Callable[[], str]] = None,
                 work_folder: Optional[Callable[[], Path]] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("New ship part (Experimental)")
        self.setObjectName("new_item_ship_part_dialog")
        self.setSizeGripEnabled(True)
        self._controller = controller
        self._viewport_factory = viewport_factory or _default_viewport
        self._open_mesh_file = open_mesh_file
        self._choose_folder = choose_folder
        self._work_folder = work_folder
        self._viewport = None
        self._retired: List[object] = []
        self._catalog = None
        self._building = False
        self._wanted_key: Optional[int] = None

        layout = QVBoxLayout(self)
        intro = QLabel("Copy a DLC ship part as a new part with its own item and gimmick keys. Every gimmick "
                       "variant is copied. The part is written into a DMM mod folder only; nothing is written "
                       "into the game. " + EXPERIMENTAL_NOTE)
        intro.setObjectName("HintLabel")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        layout.addWidget(splitter, 1)
        splitter.addWidget(self._build_list())
        splitter.addWidget(self._build_view())
        self.editor = ShipPartEditor(self)
        self.editor.open_mesh_requested.connect(self._open_mesh)
        self.editor.variant_changed.connect(lambda _gimmick: self._request_viewport())
        details = QWidget()
        details_layout = QVBoxLayout(details)
        form = QFormLayout()
        self.name = QLineEdit()
        self.name.setObjectName("shipPartName")
        self.name.setPlaceholderText("English name of the new part")
        form.addRow("Name (English):", self.name)
        self.description = QLineEdit()
        self.description.setObjectName("shipPartDescription")
        form.addRow("Description:", self.description)
        self.mod_title = QLineEdit()
        self.mod_title.setObjectName("shipPartModTitle")
        self.mod_title.setPlaceholderText("Ship parts")
        form.addRow("Mod name:", self.mod_title)
        details_layout.addLayout(form)
        details_layout.addWidget(self.editor, 1)
        splitter.addWidget(details)
        splitter.setStretchFactor(1, 1)
        self.status = QLabel("")
        self.status.setObjectName("shipPartStatus")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(self.log.fontMetrics().height() * 6)
        layout.addWidget(self.log)
        buttons = QDialogButtonBox()
        self.build_button = buttons.addButton("Build DMM mod...", QDialogButtonBox.ButtonRole.AcceptRole)
        self.build_button.setObjectName("shipPartBuild")
        self.cancel_button = buttons.addButton("Cancel build", QDialogButtonBox.ButtonRole.ActionRole)
        close = buttons.addButton("Close", QDialogButtonBox.ButtonRole.RejectRole)
        self.build_button.clicked.connect(self._build)
        self.cancel_button.clicked.connect(lambda: self._controller.cancel_operation("ship_parts"))
        close.clicked.connect(self.reject)
        layout.addWidget(buttons)
        log_message = getattr(controller, "log_message", None)
        if log_message is not None:
            log_message.connect(self._log_line)
        self._set_building(False)

    # ------------------------------------------------------------------ layout

    def _build_list(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        self.slot = QComboBox()
        self.slot.setObjectName("shipPartSlotFilter")
        self.slot.addItem("Every slot", "")
        for item in SHIP_SLOTS:
            self.slot.addItem(item.label, item.name)
        self.hull = QComboBox()
        self.hull.setObjectName("shipPartHullFilter")
        self.hull.addItem("Every hull", "")
        for item in HULLS:
            self.hull.addItem(item.label, item.key)
        self.find = QLineEdit()
        self.find.setObjectName("shipPartFind")
        self.find.setPlaceholderText("Find a ship part")
        for widget in (self.slot, self.hull):
            widget.currentIndexChanged.connect(self._refill)
        self.find.textChanged.connect(self._refill)
        layout.addWidget(self.slot)
        layout.addWidget(self.hull)
        layout.addWidget(self.find)
        self.parts = QListWidget()
        self.parts.setObjectName("shipPartTemplates")
        self.parts.currentItemChanged.connect(self._part_chosen)
        layout.addWidget(self.parts, 1)
        return page

    def _build_view(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        self.notes = QLabel("")
        self.notes.setObjectName("shipPartNotes")
        self.notes.setWordWrap(True)
        layout.addWidget(self.notes)
        self.subparts = QListWidget()
        self.subparts.setObjectName("shipPartSubParts")
        self.subparts.setMaximumHeight(self.subparts.fontMetrics().height() * 7)
        self.subparts.setToolTip("The meshes of the assembled part; choose one to replace or open it.")
        self.subparts.currentItemChanged.connect(self._subpart_chosen)
        layout.addWidget(self.subparts)
        self._viewport_slot = QVBoxLayout()
        layout.addLayout(self._viewport_slot, 1)
        self.viewport_status = QLabel("")
        self.viewport_status.setObjectName("shipPartViewportStatus")
        self.viewport_status.setWordWrap(True)
        layout.addWidget(self.viewport_status)
        return page

    # ------------------------------------------------------------------ catalogue

    def open_for(self, item_key: Optional[int] = None) -> None:
        """Show the dialog, on `item_key` when that is a ship part."""

        self._wanted_key = item_key
        self.open()
        self.reload()

    def reload(self) -> None:
        self.status.setText("Reading the DLC ship parts...")
        start = getattr(self._controller, "start_ship_catalog", None)
        if callable(start):
            start(self._catalog_ready, self._catalog_failed)

    def _catalog_ready(self, result) -> None:
        _source, self._catalog = result
        count = len(self._catalog.parts)
        self.status.setText(f"{count} ship parts. Choose one to copy.")
        self._refill()

    def _catalog_failed(self, message: str) -> None:
        self.status.setText(f"The ship parts could not be read: {message}")

    def _refill(self, *_args) -> None:
        if self._catalog is None:
            return
        current = self._wanted_key if self._wanted_key is not None else self.current_key()
        self.parts.blockSignals(True)
        self.parts.clear()
        chosen = None
        for part in self._catalog.filtered(str(self.slot.currentData() or ""), str(self.hull.currentData() or ""),
                                           self.find.text()):
            item = QListWidgetItem(f"{part.label} · {part.slot} · {', '.join(part.hulls)}")
            item.setData(KEY_ROLE, part.item_key)
            self.parts.addItem(item)
            if part.item_key == current:
                chosen = item
        self.parts.blockSignals(False)
        self._wanted_key = None
        if chosen is not None:
            self.parts.setCurrentItem(chosen)
        elif self.parts.count():
            self.parts.setCurrentRow(0)

    def current_key(self) -> Optional[int]:
        item = self.parts.currentItem()
        return int(item.data(KEY_ROLE)) if item is not None else None

    def current_part(self):
        key = self.current_key()
        return self._catalog.part(key) if key is not None and self._catalog is not None else None

    def _part_chosen(self, *_args) -> None:
        from cdmw.services.new_item_ship_parts import ship_template_notes

        part = self.current_part()
        if part is None:
            return
        self.editor.set_part(part, self._catalog)
        self.notes.setText("\n".join(ship_template_notes(part)))
        if not self.name.text().strip():
            self.name.setPlaceholderText(f"New {part.slot} (copy of {part.name or part.string_key})")
        self._request_viewport()

    def _subpart_chosen(self, *_args) -> None:
        item = self.subparts.currentItem()
        if item is None:
            return
        mesh = str(item.data(KEY_ROLE) or "")
        index = self.editor.mesh.findData(mesh)
        if index >= 0:
            self.editor.mesh.setCurrentIndex(index)

    # ------------------------------------------------------------------ 3D view

    def _ensure_viewport(self):
        if self._viewport is not None:
            return self._viewport
        try:
            viewport = self._viewport_factory(self)
        except Exception as exc:  # noqa: BLE001 - the 3D view is optional; the rest of the dialog works
            self.viewport_status.setText(f"The 3D view is not available here: {exc}")
            return None
        for name, handler in (("ready", self._viewport_ready), ("failed", self._viewport_failed)):
            signal = getattr(viewport, name, None)
            if signal is not None:
                signal.connect(handler)
        self._viewport_slot.addWidget(viewport, 1)
        self._viewport = viewport
        return viewport

    def _request_viewport(self) -> None:
        part = self.current_part()
        if part is None:
            return
        gimmick = int(self.editor.variant.currentData() or 0)
        self.subparts.clear()
        try:
            scene = self._controller.ship_preview_scene(part, gimmick)
        except ValueError as exc:
            self.viewport_status.setText(str(exc))
            return
        if scene is not None:
            for label, mesh in scene.selectable():
                item = QListWidgetItem(label)
                item.setData(KEY_ROLE, mesh)
                self.subparts.addItem(item)
            self.viewport_status.setText(" ".join(scene.notes) or "Assembled from the part's prefabs.")
        source = self._controller.ship_preview_source(part, gimmick)
        viewport = self._ensure_viewport() if source is not None else None
        if viewport is None:
            return
        viewport.show(source, token=("ship", part.item_key, gimmick), framing_key=("ship", part.item_key))

    def _viewport_ready(self, *_args) -> None:
        if not self.viewport_status.text():
            self.viewport_status.setText("Drag to turn the part, scroll to zoom.")

    def _viewport_failed(self, message: str = "") -> None:
        self.viewport_status.setText(str(message or "The 3D view could not be shown."))

    def iter_shutdown_workers(self):
        for viewport in (self._viewport, *self._retired):
            if viewport is not None and hasattr(viewport, "iter_shutdown_workers"):
                yield from viewport.iter_shutdown_workers()

    def request_shutdown(self) -> None:
        viewport, self._viewport = self._viewport, None
        if viewport is None:
            return
        stop = getattr(viewport, "request_shutdown", None)
        if callable(stop):
            stop()
        viewport.hide()
        self._retired.append(viewport)

    def reject(self) -> None:
        self.request_shutdown()
        super().reject()

    # ------------------------------------------------------------------ handoffs and build

    def _open_mesh(self, mesh: str) -> None:
        part = self.current_part()
        if part is None or not mesh:
            return
        if self._work_folder is not None:
            base = self._work_folder()
        else:
            from cdmw.app.app_folder import workspace_temp_folder

            base = workspace_temp_folder() / "ship-parts"
        self.status.setText("Preparing the mesh for the Mesh Editor...")
        self._controller.start_ship_mesh_for_editing(part, mesh, Path(base) / str(part.item_key),
                                                     self._mesh_ready, self._mesh_failed)

    def _mesh_ready(self, path) -> None:
        path = Path(path)
        opened = self._open_mesh_file(path) if self._open_mesh_file is not None else False
        self.status.setText(f"Opened {path.name} in the Mesh Editor. Export the edited mesh, then choose it as the "
                            "replacement mesh." if opened else f"Wrote {path} for editing; open it in the Mesh Editor.")

    def _mesh_failed(self, message: str) -> None:
        self.status.setText(f"The mesh could not be prepared: {message}")

    def request(self):
        """The `ShipCloneRequest` the dialog holds; raises `ValueError` with the reason."""

        from cdmw.services.new_item_ship_parts import ShipCloneRequest

        part = self.current_part()
        if part is None:
            raise ValueError("Choose a ship part to copy.")
        name = self.name.text().strip()
        if not name:
            raise ValueError("Give the new part an English name.")
        try:
            edit = self.editor.edit()
        except RecipeError as exc:
            raise ValueError(str(exc)) from exc
        description = self.description.text().strip()
        return ShipCloneRequest(
            template=part.item_key, names={"eng": name}, descriptions={"eng": description} if description else {},
            stats=tuple((s.level, s.status_key, s.value) for s in edit.stats),
            prices=tuple((p.currency, p.price) for p in edit.prices), materials=edit.materials, meshes=edit.meshes,
            hulls=edit.hulls, cross_hull=self.editor.cross_hull.isChecked(), shops=edit.shops)

    def _build(self) -> None:
        try:
            request = self.request()
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        parent = self._choose_folder() if self._choose_folder else QFileDialog.getExistingDirectory(
            self, "Choose where the DMM mod folder goes", "")
        if not parent:
            return
        title = self.mod_title.text().strip() or request.names["eng"]
        self._set_building(True)
        self.status.setText(f"Building {title}...")
        if not self._controller.start_ship_build(request, Path(parent), title, self._built, self._build_failed):
            self._set_building(False)

    def _built(self, result) -> None:
        plan, export = result
        self._set_building(False)
        keys = ", ".join(f"item {record['item_key']}, gimmicks " + ", ".join(str(v) for v in record["gimmicks"].values())
                         for record in plan.clones.values())
        self.status.setText(f"Wrote {export.folder} ({keys}). Add it in DMM and enable it. Untested in game.")
        for line in (*plan.summary, *plan.warnings):
            self._log_line(line)

    def _build_failed(self, message: str) -> None:
        self._set_building(False)
        self.status.setText(f"The ship part could not be built: {message}")

    def _set_building(self, building: bool) -> None:
        self._building = bool(building)
        self.build_button.setEnabled(not building)
        self.cancel_button.setEnabled(bool(building))

    def _log_line(self, line: str) -> None:
        if str(line).strip():
            self.log.appendPlainText(str(line))
