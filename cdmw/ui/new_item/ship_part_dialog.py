"""Create New Item's Ship Parts workspace (embedded mode + standalone dialog compatibility)."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, List, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QButtonGroup,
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
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from cdmw.domain.ship_parts.catalog import HULLS, SHIP_SLOTS
from cdmw.domain.ship_parts.delivery import EXPERIMENTAL_NOTE
from cdmw.domain.ship_parts.recipe import RecipeError
from cdmw.ui.new_item.ship_part_editor import ShipPartEditor
from cdmw.ui.shell.theme_controller import apply_relative_font
from cdmw.ui.wrapping_layout import WrappingLayout

KEY_ROLE = Qt.ItemDataRole.UserRole


def _default_viewport(parent: QWidget):
    from cdmw.ui.new_item.item_preview import ItemPreviewFrame

    frame = ItemPreviewFrame(parent)
    frame.set_cache_mode("balanced")
    frame.set_gizmo_toggle_visible(False)
    frame.setMinimumHeight(280)
    return frame


class ShipPartWorkspace(QWidget):
    """Choose a shipped ship part, edit the copy in 3D + stats, Build DMM mod."""

    def __init__(
        self,
        controller,
        parent: Optional[QWidget] = None,
        *,
        viewport_factory: Optional[Callable[[QWidget], object]] = None,
        open_mesh_file: Optional[Callable[[Path], bool]] = None,
        choose_folder: Optional[Callable[[], str]] = None,
        work_folder: Optional[Callable[[], Path]] = None,
        on_back: Optional[Callable[[], None]] = None,
        show_close: bool = False,
        on_close: Optional[Callable[[], None]] = None,
        draft_path: Optional[Path] = None,
        draft_root: Optional[Callable[[], object]] = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("new_item_ship_part_workspace")
        self._controller = controller
        self._viewport_factory = viewport_factory or _default_viewport
        self._open_mesh_file = open_mesh_file
        self._choose_folder = choose_folder
        self._work_folder = work_folder
        self._on_back = on_back
        self._on_close = on_close
        self._draft_path = draft_path
        self._draft_root = draft_root
        self._viewport = None
        self._retired: List[object] = []
        self._catalog = None
        self._building = False
        self._catalog_loading = False
        self._closing = False
        self._wanted_key: Optional[int] = None
        self._override_wanted_key: Optional[int] = None
        self._override_page = None
        self._override_clones: dict = {}
        self._mode = "clone"

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(6)

        header = WrappingLayout()
        header.setSpacing(8)
        if on_back is not None:
            self.back_button = QPushButton("← Equipment & Usables")
            self.back_button.setObjectName("shipPartBackToEquipment")
            self.back_button.clicked.connect(on_back)
            header.addWidget(self.back_button)
        else:
            self.back_button = None

        self.override_mode_button = QPushButton("Edit Existing Ship Parts (Override)")
        self.override_mode_button.setObjectName("shipPartModeOverride")
        self.override_mode_button.setCheckable(True)
        self.clone_mode_button = QPushButton("Clone as New Ship Part")
        self.clone_mode_button.setObjectName("shipPartModeClone")
        self.clone_mode_button.setCheckable(True)
        self.clone_mode_button.setChecked(True)
        self._ship_mode_group = QButtonGroup(self)
        self._ship_mode_group.setExclusive(True)
        self._ship_mode_group.addButton(self.override_mode_button)
        self._ship_mode_group.addButton(self.clone_mode_button)
        self.override_mode_button.clicked.connect(lambda: self.set_mode("override"))
        self.clone_mode_button.clicked.connect(lambda: self.set_mode("clone"))
        header.addWidget(self.override_mode_button)
        header.addWidget(self.clone_mode_button)

        self.mode_intro = QLabel(
            "Copy a DLC ship part (sail, prow, stern, cannon) into a DMM mod folder with all gimmick variants. "
            + EXPERIMENTAL_NOTE
        )
        self.mode_intro.setObjectName("HintLabel")
        self.mode_intro.setWordWrap(True)
        header.addWidget(self.mode_intro)
        layout.addLayout(header)

        self._ship_mode_stack = QStackedWidget(self)
        self._ship_mode_stack.setObjectName("shipPartModeStack")
        layout.addWidget(self._ship_mode_stack, 1)

        clone_container = QWidget(self._ship_mode_stack)
        clone_layout = QVBoxLayout(clone_container)
        clone_layout.setContentsMargins(0, 0, 0, 0)
        clone_layout.setSpacing(6)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setObjectName("shipPartSplitter")
        splitter.setChildrenCollapsible(False)
        clone_layout.addWidget(splitter, 1)
        splitter.addWidget(self._build_list())
        splitter.addWidget(self._build_view())

        self.editor = ShipPartEditor(self, for_clone=True)
        self.editor.open_mesh_requested.connect(self._open_mesh)
        self.editor.variant_changed.connect(lambda _gimmick: self._request_viewport())
        details = QWidget()
        details.setMinimumWidth(280)
        details_layout = QVBoxLayout(details)
        details_layout.setContentsMargins(6, 4, 4, 4)
        details_layout.setSpacing(6)
        details_title = QLabel("New Part Identity & Edits")
        apply_relative_font(details_title, bold=True)
        details_layout.addWidget(details_title)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.name = QLineEdit()
        self.name.setObjectName("shipPartName")
        self.name.setPlaceholderText("English name of the new part")
        form.addRow("Name (English):", self.name)
        self.description = QLineEdit()
        self.description.setObjectName("shipPartDescription")
        self.description.setPlaceholderText("Optional English tooltip description")
        form.addRow("Description:", self.description)
        self.mod_title = QLineEdit()
        self.mod_title.setObjectName("shipPartModTitle")
        self.mod_title.setPlaceholderText("Ship parts")
        form.addRow("Mod name:", self.mod_title)
        details_layout.addLayout(form)
        details_layout.addWidget(self.editor, 1)
        splitter.addWidget(details)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 2)
        splitter.setStretchFactor(2, 1)
        splitter.setSizes([250, 660, 330])

        status_row = QHBoxLayout()
        status_row.setSpacing(6)
        self.status = QLabel("Choose a ship part to copy, rename it, and click Build DMM mod.")
        self.status.setObjectName("shipPartStatus")
        self.status.setWordWrap(True)
        self.log_toggle = QPushButton("Build log ▸")
        self.log_toggle.setObjectName("shipPartLogToggle")
        self.log_toggle.setCheckable(True)
        self.log_toggle.setChecked(False)
        self.log_toggle.toggled.connect(self._toggle_log)
        status_row.addWidget(self.status, 1)
        status_row.addWidget(self.log_toggle)
        self.cancel_button = QPushButton("Cancel build")
        self.cancel_button.setObjectName("shipPartCancel")
        self.cancel_button.clicked.connect(lambda: self._controller.cancel_operation("ship_parts"))
        status_row.addWidget(self.cancel_button)
        self.build_button = QPushButton("Build DMM mod...")
        self.build_button.setObjectName("shipPartBuild")
        self.build_button.setProperty("newItemPrimary", True)
        self.build_button.clicked.connect(self._build)
        status_row.addWidget(self.build_button)
        if show_close:
            self.close_button = QPushButton("Close")
            self.close_button.clicked.connect(self._handle_close)
            status_row.addWidget(self.close_button)
        else:
            self.close_button = None
        clone_layout.addLayout(status_row)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(self.log.fontMetrics().height() * 6)
        self.log.setVisible(False)
        clone_layout.addWidget(self.log)
        self._ship_mode_stack.addWidget(clone_container)
        self._override_placeholder = QWidget(self._ship_mode_stack)
        self._ship_mode_stack.addWidget(self._override_placeholder)
        self._log_connected = False
        log_message = getattr(controller, "log_message", None)
        if log_message is not None:
            log_message.connect(self._log_line)
            self._log_connected = True
        self._set_building(False)

    def _handle_close(self) -> None:
        if callable(self._on_close):
            self._on_close()

    # ------------------------------------------------------------------ layout

    def _build_list(self) -> QWidget:
        page = QWidget()
        page.setMinimumWidth(240)
        page.setMaximumWidth(360)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 4, 6, 4)
        layout.setSpacing(6)
        heading = QLabel("DLC Ship Parts")
        apply_relative_font(heading, bold=True)
        layout.addWidget(heading)
        self.slot = QComboBox()
        self.slot.setObjectName("shipPartSlotFilter")
        self.slot.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.slot.setMinimumContentsLength(10)
        self.slot.addItem("Every slot", "")
        for item in SHIP_SLOTS:
            self.slot.addItem(item.label, item.name)
        self.hull = QComboBox()
        self.hull.setObjectName("shipPartHullFilter")
        self.hull.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.hull.setMinimumContentsLength(10)
        self.hull.addItem("Every hull", "")
        for item in HULLS:
            self.hull.addItem(item.label, item.key)
        self.find = QLineEdit()
        self.find.setObjectName("shipPartFind")
        self.find.setPlaceholderText("Search ship parts...")
        self._find_timer = QTimer(self)
        self._find_timer.setSingleShot(True)
        self._find_timer.setInterval(150)
        self._find_timer.timeout.connect(self._refill)
        for widget in (self.slot, self.hull):
            widget.currentIndexChanged.connect(self._refill)
        self.find.textChanged.connect(lambda _text: self._find_timer.start())
        layout.addWidget(self.slot)
        layout.addWidget(self.hull)
        layout.addWidget(self.find)
        self.parts = QListWidget()
        self.parts.setObjectName("shipPartTemplates")
        self.parts.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.parts.currentItemChanged.connect(self._part_chosen)
        layout.addWidget(self.parts, 1)
        return page

    def _build_view(self) -> QWidget:
        page = QWidget()
        page.setMinimumWidth(360)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(6)
        self.notes = QLabel("Select a part on the left to inspect its 3D model, sub-parts, and gimmick variants.")
        self.notes.setObjectName("shipPartNotes")
        self.notes.setWordWrap(True)
        layout.addWidget(self.notes)
        self.subparts = QListWidget()
        self.subparts.setObjectName("shipPartSubParts")
        self.subparts.setMaximumHeight(self.subparts.fontMetrics().height() * 4)
        self.subparts.setToolTip("The meshes of the assembled part; choose one to replace or open it.")
        self.subparts.currentItemChanged.connect(self._subpart_chosen)
        self.subparts.setVisible(False)
        layout.addWidget(self.subparts)
        viewport_host = QWidget()
        viewport_host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        viewport_host.setMinimumHeight(280)
        self._viewport_slot = QVBoxLayout(viewport_host)
        self._viewport_slot.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(viewport_host, 1)
        self.viewport_status = QLabel("")
        self.viewport_status.setObjectName("shipPartViewportStatus")
        self.viewport_status.setWordWrap(True)
        layout.addWidget(self.viewport_status)
        return page

    # ------------------------------------------------------------------ mode & catalogue

    def current_mode(self) -> str:
        return self._mode

    @property
    def override_page(self):
        return self._override_page

    def ensure_override_page(self):
        """Lazily construct and mount the embedded ShipPartsPage for Override mode."""
        if self._override_page is not None:
            return self._override_page
        from cdmw.ui.new_item.ship_parts_page import ShipPartsActions, ShipPartsPage

        actions = ShipPartsActions(
            reload=lambda: self.reload(force=True),
            export=self._export_override_recipe,
            open_mod=self._open_override_mod,
            clone=lambda key: self.open_for(key, mode="clone"),
            open_mesh=lambda part, mesh: self._open_override_mesh(part, mesh),
            preview_source=self._controller.ship_preview_source,
            preview_scene=self._controller.ship_preview_scene,
            draft_path=self._draft_path,
            draft_root=self._draft_root,
            viewport_factory=self._viewport_factory,
        )
        page = ShipPartsPage(actions, self)
        idx = self._ship_mode_stack.indexOf(self._override_placeholder)
        if idx >= 0:
            old = self._ship_mode_stack.widget(idx)
            self._ship_mode_stack.removeWidget(old)
            old.deleteLater()
            self._ship_mode_stack.insertWidget(idx, page)
        else:
            self._ship_mode_stack.addWidget(page)
        self._override_page = page
        if self._catalog is not None:
            page.set_catalog(self._catalog)
        return page

    def set_mode(self, mode: str) -> None:
        normalized = "override" if mode == "override" else "clone"
        self._mode = normalized
        if normalized == "override":
            self.override_mode_button.setChecked(True)
            self.mode_intro.setText(
                "Edit existing DLC ship parts (stats, appearance, meshes, hulls, or shops) and export as a DMM mod. "
                + EXPERIMENTAL_NOTE
            )
            page = self.ensure_override_page()
            self._ship_mode_stack.setCurrentWidget(page)
            if page.catalog is None:
                if self._catalog is not None:
                    page.set_catalog(self._catalog)
                else:
                    page.show_loading()
                    self.reload()
        else:
            self.clone_mode_button.setChecked(True)
            self.mode_intro.setText(
                "Copy a DLC ship part (sail, prow, stern, cannon) into a DMM mod folder with all gimmick variants. "
                + EXPERIMENTAL_NOTE
            )
            self._ship_mode_stack.setCurrentIndex(0)

    def open_for(self, item_key: Optional[int] = None, *, mode: Optional[str] = None) -> None:
        """Select `item_key` (if it is a ship part) and refresh the ship catalog."""

        target_mode = mode if mode is not None else self._mode
        if target_mode == "override":
            self._override_wanted_key = item_key
            self.show()
            self.set_mode("override")
            if self._override_page is not None and self._override_page.catalog is not None and item_key is not None:
                self._override_page.select_part(int(item_key))
                self._override_wanted_key = None
            elif self._catalog is None:
                self.reload()
            return

        self._wanted_key = item_key
        self.show()
        self.set_mode("clone")
        self.reload()

    def reload(self, *, force: bool = False) -> None:
        self._catalog_loading = True
        self.status.setText("Reading the DLC ship parts...")
        if self._override_page is not None:
            self._override_page.show_loading()
        start = getattr(self._controller, "start_ship_catalog", None)
        if callable(start):
            import inspect

            try:
                accepts_force = "force" in inspect.signature(start).parameters
            except (TypeError, ValueError):
                accepts_force = False
            started = start(self._catalog_ready, self._catalog_failed, force=force) if accepts_force else start(
                self._catalog_ready, self._catalog_failed
            )
            if started is False:
                self._catalog_loading = False
                if self._override_page is not None:
                    self._override_page.show_load_error("Create New Item is busy; try reloading ship parts again.")
                return
            return
        self._catalog_loading = False
        if self._override_page is not None:
            self._override_page.show_load_error("Ship catalogue loader is unavailable.")

    def _catalog_ready(self, result) -> None:
        self._catalog_loading = False
        _source, self._catalog = result
        count = len(self._catalog.parts)
        self.status.setText(f"{count} ship parts. Choose one to copy.")
        self._refill()
        if self._override_page is not None:
            self._override_page.set_catalog(self._catalog)
            if self._override_wanted_key is not None:
                self._override_page.select_part(int(self._override_wanted_key))
                self._override_wanted_key = None

    def _catalog_failed(self, message: str) -> None:
        self._catalog_loading = False
        self.status.setText(f"The ship parts could not be read: {message}")
        if self._override_page is not None:
            self._override_page.show_load_error(f"The ship parts could not be read: {message}")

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
        self.notes.setText("\n".join(ship_template_notes(part)[:-1]))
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
        self.subparts.setVisible(self.subparts.count() > 1)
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
        if self._override_page is not None and hasattr(self._override_page, "iter_shutdown_workers"):
            yield from self._override_page.iter_shutdown_workers()

    def request_shutdown(self) -> None:
        self._closing = True
        self._find_timer.stop()
        if self._log_connected:
            log_message = getattr(self._controller, "log_message", None)
            if log_message is not None:
                try:
                    log_message.disconnect(self._log_line)
                except (RuntimeError, TypeError):
                    pass
                finally:
                    self._log_connected = False
            else:
                self._log_connected = False
        if self._override_page is not None:
            self._override_page.shutdown()
        viewport, self._viewport = self._viewport, None
        if viewport is None:
            return
        stop = getattr(viewport, "request_shutdown", None)
        if callable(stop):
            stop()
        viewport.hide()
        self._retired.append(viewport)

    # ------------------------------------------------------------------ override mode helpers

    def _open_override_mesh(self, part, mesh: str) -> None:
        if part is None or not mesh:
            return
        if self._work_folder is not None:
            base = self._work_folder()
        else:
            from cdmw.app.app_folder import workspace_temp_folder

            base = workspace_temp_folder() / "ship-parts"
        if self._override_page is not None:
            self._override_page.set_status("Preparing the mesh for the Mesh Editor...")
        self._controller.start_ship_mesh_for_editing(
            part,
            mesh,
            Path(base) / str(part.item_key),
            self._override_mesh_ready,
            lambda msg: self._override_page is not None and self._override_page.set_status(f"The mesh could not be prepared: {msg}", error=True),
        )

    def _override_mesh_ready(self, path) -> None:
        path = Path(path)
        opened = self._open_mesh_file(path) if self._open_mesh_file is not None else False
        if self._override_page is not None:
            self._override_page.set_status(
                f"Opened {path.name} in the Mesh Editor. Export the edited mesh, then choose it as the replacement mesh."
                if opened
                else f"Wrote {path} for editing; open it in the Mesh Editor."
            )

    def _open_override_mod(self) -> None:
        from cdmw.services.ship_parts_service import ShipPartsError, read_ship_mod

        page = self._override_page
        if page is None:
            return
        chosen = QFileDialog.getExistingDirectory(page, "Open Ship Parts Mod", "")
        if not chosen:
            return
        try:
            recipe, manifest = read_ship_mod(chosen)
        except ShipPartsError as exc:
            QMessageBox.warning(page, "Open Ship Parts Mod", str(exc))
            return
        self._override_clones = dict(manifest.get("clones") or {})
        page.set_recipe(
            recipe,
            f"Opened {manifest.get('title') or Path(chosen).name}: {len(recipe.overrides)} override(s), {len(recipe.clones)} new part(s).",
        )

    def _export_override_recipe(self, recipe) -> None:
        page = self._override_page
        if page is None:
            return
        parent = self._choose_folder() if self._choose_folder else QFileDialog.getExistingDirectory(
            page, "Choose where the DMM mod folder goes", ""
        )
        if not parent:
            return
        title = (recipe.title or "").strip() or "Ship Parts"
        page.set_status(f"Writing the ship-part mod {title}...")
        start = getattr(self._controller, "start_ship_override_export", None)
        if not callable(start):
            page.set_status("Ship part export is not available on this controller.", error=True)
            return

        def _done(result) -> None:
            _plan, export = result
            lines = [f"Wrote {export.folder}", f"{len(export.paths)} file(s)."]
            if export.operations_file is not None:
                lines.append(f"Shop lines: {export.operations_file.name}")
            lines.append("Add the folder in DMM and enable it. Experimental: untested in game.")
            page.set_status(lines[0])
            QMessageBox.information(page, "Ship Parts Mod", "\n".join(lines))

        def _failed(message: str) -> None:
            page.set_status(f"Export failed: {message}", error=True)
            QMessageBox.warning(page, "Export Ship Parts Mod (Experimental)", str(message))

        start(recipe, Path(parent), title, _done, _failed, earlier_clones=self._override_clones)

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
        start = self._controller.start_ship_build
        import inspect

        try:
            accepts_cancel = "on_cancel" in inspect.signature(start).parameters
        except (TypeError, ValueError):
            accepts_cancel = False
        kwargs = {"on_cancel": self._build_cancelled} if accepts_cancel else {}
        if not start(request, Path(parent), title, self._built, self._build_failed, **kwargs):
            self._set_building(False)

    def _build_cancelled(self) -> None:
        self._set_building(False)
        self.status.setText("Ship part build cancelled.")

    def _built(self, result) -> None:
        plan, export = result
        self._set_building(False)
        keys = ", ".join(f"item {record['item_key']}, gimmicks " + ", ".join(str(v) for v in record["gimmicks"].values())
                         for record in plan.clones.values())
        self.status.setText(f"Wrote {export.folder} ({keys}). Add it in DMM and enable it. Untested in game.")
        for line in (*plan.summary, *plan.warnings):
            self._append_log_line(line)
        if plan.warnings:
            self.log_toggle.setChecked(True)

    def _build_failed(self, message: str) -> None:
        self._set_building(False)
        self.status.setText(f"The ship part could not be built: {message}")
        self._append_log_line(message)
        self.log_toggle.setChecked(True)

    def _set_building(self, building: bool) -> None:
        self._building = bool(building)
        self.build_button.setEnabled(not building)
        self.cancel_button.setEnabled(bool(building))

    def _toggle_log(self, checked: bool) -> None:
        self.log.setVisible(bool(checked))
        self.log_toggle.setText("Build log ▾" if checked else "Build log ▸")

    def _append_log_line(self, line: str) -> None:
        text = str(line).strip()
        if not text:
            return
        if text.startswith("Read ") and "ship part" in text.lower():
            self.status.setText(text)
            return
        self.log.appendPlainText(text)

    def _log_line(self, line: str) -> None:
        if not self._building and not self._catalog_loading:
            return
        self._append_log_line(line)


class ShipPartDialog(QDialog):
    """Standalone modal wrapper hosting `ShipPartWorkspace` for legacy dialog callers & tests."""

    def __init__(
        self,
        controller,
        parent: Optional[QWidget] = None,
        *,
        viewport_factory: Optional[Callable[[QWidget], object]] = None,
        open_mesh_file: Optional[Callable[[Path], bool]] = None,
        choose_folder: Optional[Callable[[], str]] = None,
        work_folder: Optional[Callable[[], Path]] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("New ship part (Experimental)")
        self.setObjectName("new_item_ship_part_dialog")
        self.setSizeGripEnabled(True)
        self.resize(1280, 780)
        self.setMinimumSize(960, 620)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.workspace = ShipPartWorkspace(
            controller,
            self,
            viewport_factory=viewport_factory,
            open_mesh_file=open_mesh_file,
            choose_folder=choose_folder,
            work_folder=work_folder,
            show_close=True,
            on_close=self.reject,
        )
        layout.addWidget(self.workspace, 1)

    def open_for(self, item_key: Optional[int] = None) -> None:
        self.open()
        self.workspace.open_for(item_key)

    def reload(self) -> None:
        self.workspace.reload()

    def current_key(self) -> Optional[int]:
        return self.workspace.current_key()

    def current_part(self):
        return self.workspace.current_part()

    def request(self):
        return self.workspace.request()

    def iter_shutdown_workers(self):
        return self.workspace.iter_shutdown_workers()

    def request_shutdown(self) -> None:
        self.workspace.request_shutdown()

    def reject(self) -> None:
        self.workspace.request_shutdown()
        super().reject()

    def __getattr__(self, name: str):
        return getattr(self.workspace, name)


__all__ = ["KEY_ROLE", "ShipPartDialog", "ShipPartWorkspace"]
