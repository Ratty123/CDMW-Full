"""The edits of one ship part: stats and prices, appearance, hulls and shops.

Shared by Create New Item's New ship part... (a clone's edits) and Prefabs & World > Ship
Parts (a shipped part's override). Presentation only: it turns what the user set into a
`ShipPartEdit`; planning, checks against the game and writing happen on a worker.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from cdmw.domain.ship_parts.catalog import HULLS
from cdmw.domain.ship_parts.recipe import (
    KIND_COLOR,
    KIND_FLOAT,
    KIND_TEXTURE,
    MaterialEdit,
    MeshSwap,
    PriceEdit,
    RecipeError,
    ShipPartEdit,
    StatEdit,
)

MESH_FILTER = "Ship part meshes (*.pam *.pamlod *.pac);;All files (*)"
_KIND_LABELS = ((KIND_TEXTURE, "Texture"), (KIND_COLOR, "Colour"), (KIND_FLOAT, "Number"))
_ALL = ""


def _cell(text: str, *, editable: bool = False) -> QTableWidgetItem:
    item = QTableWidgetItem(str(text))
    if not editable:
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
    return item


class ShipPartEditor(QWidget):
    """Three tabs of edits for one part; `edit()` reads them back as a `ShipPartEdit`."""

    changed = Signal()
    #: A mesh the user wants to open in the Mesh Editor (3D PBR Paint and Blender Bridge live there).
    open_mesh_requested = Signal(str)
    #: The variant chosen for material edits (0: every variant); the 3D view follows it.
    variant_changed = Signal(int)

    def __init__(self, parent: Optional[QWidget] = None, *, choose_mesh: Optional[Callable[[], str]] = None) -> None:
        super().__init__(parent)
        self.setObjectName("shipPartEditor")
        self._part = None
        self._catalog = None
        self._filling = False
        self._choose_mesh = choose_mesh
        self._meshes: dict[str, tuple[str, str]] = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("shipPartEditorTabs")
        layout.addWidget(self.tabs)
        self.tabs.addTab(self._build_values(), "Stats && price")
        self.tabs.addTab(self._build_appearance(), "Appearance")
        self.tabs.addTab(self._build_hulls(), "Hulls && shops")

    # ------------------------------------------------------------------ layout

    def _build_values(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        hint = QLabel("Change the part's shipped stats and prices. A stat the part does not ship cannot be added.")
        hint.setObjectName("HintLabel")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.stats = QTableWidget(0, 3)
        self.stats.setObjectName("shipPartStats")
        self.stats.setHorizontalHeaderLabels(["Enhancement level", "Ship stat", "Stat value"])
        self.stats.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.stats.itemChanged.connect(self._emit_changed)
        layout.addWidget(self.stats, 1)
        self.prices = QTableWidget(0, 2)
        self.prices.setObjectName("shipPartPrices")
        self.prices.setHorizontalHeaderLabels(["Currency item", "Ship part price"])
        self.prices.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.prices.itemChanged.connect(self._emit_changed)
        self.prices.setMaximumHeight(self.prices.fontMetrics().height() * 6)
        layout.addWidget(self.prices)
        return page

    def _build_appearance(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        form = QFormLayout()
        self.variant = QComboBox()
        self.variant.setObjectName("shipPartVariant")
        self.variant.setToolTip("Material edits apply to every gimmick variant, or only to the one chosen here.")
        self.variant.currentIndexChanged.connect(self._variant_chosen)
        form.addRow("Variant:", self.variant)
        self.material_file = QComboBox()
        self.material_file.setObjectName("shipPartMaterialFile")
        form.addRow("Material file:", self.material_file)
        layout.addLayout(form)
        self.materials = QTableWidget(0, 4)
        self.materials.setObjectName("shipPartMaterials")
        self.materials.setHorizontalHeaderLabels(["Material file", "Material name", "Parameter", "New value"])
        self.materials.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.materials.itemChanged.connect(self._emit_changed)
        layout.addWidget(self.materials, 1)
        row = QHBoxLayout()
        self.parameter = QLineEdit()
        self.parameter.setObjectName("shipPartParameter")
        self.parameter.setPlaceholderText("_baseColorTexture")
        self.kind = QComboBox()
        self.kind.setObjectName("shipPartParameterKind")
        for key, label in _KIND_LABELS:
            self.kind.addItem(label, key)
        self.value = QLineEdit()
        self.value.setObjectName("shipPartParameterValue")
        self.value.setPlaceholderText("object/texture/my_texture.dds or 0.8 0.6 0.4")
        self.add_material = QPushButton("Add material edit")
        self.add_material.setObjectName("shipPartAddMaterial")
        self.add_material.clicked.connect(self._add_material)
        self.remove_material = QPushButton("Remove material edit")
        self.remove_material.setObjectName("shipPartRemoveMaterial")
        self.remove_material.clicked.connect(self._remove_material)
        for widget in (self.parameter, self.kind, self.value, self.add_material, self.remove_material):
            row.addWidget(widget)
        layout.addLayout(row)
        mesh_box = QGroupBox("Replace a mesh")
        mesh_layout = QFormLayout(mesh_box)
        self.mesh = QComboBox()
        self.mesh.setObjectName("shipPartMesh")
        mesh_layout.addRow("Mesh:", self.mesh)
        buttons = QHBoxLayout()
        self.choose_mesh_button = QPushButton("Choose replacement mesh...")
        self.choose_mesh_button.setObjectName("shipPartChooseMesh")
        self.choose_mesh_button.clicked.connect(self._choose_replacement)
        self.clear_mesh_button = QPushButton("Keep the shipped mesh")
        self.clear_mesh_button.setObjectName("shipPartClearMesh")
        self.clear_mesh_button.clicked.connect(self._clear_replacement)
        self.open_mesh_button = QPushButton("Open in Mesh Editor...")
        self.open_mesh_button.setObjectName("shipPartOpenMesh")
        self.open_mesh_button.setToolTip("Edit a copy in the Mesh Editor (3D PBR Paint and Edit in Blender are there), "
                                         "export it, then choose it as the replacement mesh.")
        self.open_mesh_button.clicked.connect(lambda: self.open_mesh_requested.emit(str(self.mesh.currentData() or "")))
        for widget in (self.choose_mesh_button, self.clear_mesh_button, self.open_mesh_button):
            buttons.addWidget(widget)
        mesh_layout.addRow(buttons)
        self.mesh_state = QLabel("")
        self.mesh_state.setObjectName("shipPartMeshState")
        self.mesh_state.setWordWrap(True)
        mesh_layout.addRow(self.mesh_state)
        self.mesh.currentIndexChanged.connect(self._show_mesh_state)
        layout.addWidget(mesh_box)
        return page

    def _build_hulls(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        self.cross_hull = QCheckBox("Experimental cross-hull unlock")
        self.cross_hull.setObjectName("shipPartCrossHull")
        self.cross_hull.setToolTip("Let the part fit other hulls by copying the docking layout of a shipped part "
                                   "that fits them. Scale and clipping on those hulls are untested in game.")
        self.cross_hull.toggled.connect(self._cross_hull_toggled)
        layout.addWidget(self.cross_hull)
        hulls = QGroupBox("Hulls")
        hull_layout = QVBoxLayout(hulls)
        self.hull_boxes: dict[str, QCheckBox] = {}
        for item in HULLS:
            box = QCheckBox(item.label)
            box.setObjectName(f"shipPartHull_{item.key}")
            box.toggled.connect(self._emit_changed)
            hull_layout.addWidget(box)
            self.hull_boxes[item.key] = box
        layout.addWidget(hulls)
        shops = QGroupBox("Sold at")
        self.shop_layout = QVBoxLayout(shops)
        self.shop_boxes: dict[str, QCheckBox] = {}
        layout.addWidget(shops)
        layout.addStretch(1)
        return page

    # ------------------------------------------------------------------ filling

    def set_part(self, part, catalog, edit: Optional[ShipPartEdit] = None) -> None:
        """Show `part` with `edit` applied (None: as shipped)."""

        from cdmw.domain.ship_parts.recipe import ShipPartEdit as Edit

        self._filling = True
        try:
            self._part, self._catalog = part, catalog
            edit = edit or Edit(item_key=getattr(part, "item_key", 0) or 0)
            stat_values = {(s.level, s.status_key): s.value for s in edit.stats}
            self.stats.setRowCount(0)
            for stat in getattr(part, "stats", ()):
                row = self.stats.rowCount()
                self.stats.insertRow(row)
                self.stats.setItem(row, 0, _cell(stat.level))
                name = _cell(stat.name)
                name.setData(Qt.ItemDataRole.UserRole, (stat.level, stat.status_key, stat.value))
                self.stats.setItem(row, 1, name)
                self.stats.setItem(row, 2, _cell(stat_values.get((stat.level, stat.status_key), stat.value),
                                                 editable=True))
            price_values = {p.currency: p.price for p in edit.prices}
            self.prices.setRowCount(0)
            for currency, price in getattr(part, "prices", ()):
                row = self.prices.rowCount()
                self.prices.insertRow(row)
                label = _cell("Silver" if currency == 1 else f"Item {currency}")
                label.setData(Qt.ItemDataRole.UserRole, (currency, price))
                self.prices.setItem(row, 0, label)
                self.prices.setItem(row, 1, _cell(price_values.get(currency, price), editable=True))
            self.variant.blockSignals(True)
            self.variant.clear()
            self.variant.addItem("Every variant", 0)
            for gimmick in part.graph.gimmicks:
                self.variant.addItem(f"Gimmick {gimmick.key} ({gimmick.role})", gimmick.key)
            self.variant.blockSignals(False)
            self._fill_material_files(0)
            self.materials.setRowCount(0)
            for value in edit.materials:
                self._append_material(value)
            self._meshes = {swap.target: (swap.source, swap.sha256) for swap in edit.meshes}
            self.mesh.blockSignals(True)
            self.mesh.clear()
            for path in part.graph.meshes():
                self.mesh.addItem(path.rsplit("/", 1)[-1], path)
            self.mesh.blockSignals(False)
            self._show_mesh_state()
            shipped = set(part.hulls)
            self.cross_hull.setChecked(bool(edit.hulls))
            for key, box in self.hull_boxes.items():
                box.setChecked(key in shipped or key in edit.hulls)
                box.setProperty("shipped", key in shipped)
            self._cross_hull_toggled(self.cross_hull.isChecked())
            for box in self.shop_boxes.values():
                box.deleteLater()
            self.shop_boxes = {}
            for shop in getattr(catalog, "shops", ()):
                box = QCheckBox(f"{shop.name} ({shop.table})")
                box.setObjectName(f"shipPartShop_{shop.key}")
                sold = part.item_key in shop.items if part.item_key else False
                box.setChecked(sold or shop.name in edit.shops)
                box.setEnabled(not sold)
                box.toggled.connect(self._emit_changed)
                self.shop_layout.addWidget(box)
                self.shop_boxes[shop.name] = box
        finally:
            self._filling = False

    def _fill_material_files(self, gimmick: int) -> None:
        self.material_file.clear()
        self.material_file.addItem("Every material file", _ALL)
        if self._part is not None:
            for path in self._part.graph.sidecars(gimmick):
                self.material_file.addItem(path.rsplit("/", 1)[-1], path)

    def _variant_chosen(self, _index: int) -> None:
        gimmick = int(self.variant.currentData() or 0)
        self._fill_material_files(gimmick)
        self.variant_changed.emit(gimmick)

    def _cross_hull_toggled(self, on: bool) -> None:
        for box in self.hull_boxes.values():
            box.setEnabled(bool(on) and not box.property("shipped"))
        self._emit_changed()

    def _append_material(self, value: MaterialEdit) -> None:
        row = self.materials.rowCount()
        self.materials.insertRow(row)
        scope = _cell(value.file.rsplit("/", 1)[-1] if value.file else "Every material file")
        scope.setData(Qt.ItemDataRole.UserRole, (value.gimmick, value.file, value.kind))
        self.materials.setItem(row, 0, scope)
        self.materials.setItem(row, 1, _cell(value.material or "Every material", editable=False))
        self.materials.setItem(row, 2, _cell(value.parameter))
        self.materials.setItem(row, 3, _cell(value.value, editable=True))

    def _add_material(self) -> None:
        try:
            value = MaterialEdit(parameter=self.parameter.text(), value=self.value.text(),
                                 kind=str(self.kind.currentData()), gimmick=int(self.variant.currentData() or 0),
                                 file=str(self.material_file.currentData() or ""))
        except RecipeError as exc:
            self.mesh_state.setText(str(exc))
            return
        self._append_material(value)
        self._emit_changed()

    def _remove_material(self) -> None:
        row = self.materials.currentRow()
        if row >= 0:
            self.materials.removeRow(row)
            self._emit_changed()

    def _choose_replacement(self) -> None:
        target = str(self.mesh.currentData() or "")
        if not target:
            return
        chosen = self._choose_mesh() if self._choose_mesh else QFileDialog.getOpenFileName(
            self, "Choose replacement mesh", "", MESH_FILTER)[0]
        if not chosen:
            return
        try:
            data = Path(chosen).read_bytes()
        except OSError as exc:
            self.mesh_state.setText(f"{Path(chosen).name} cannot be read: {exc}")
            return
        self._meshes[target] = (str(chosen), hashlib.sha256(data).hexdigest())
        self._show_mesh_state()
        self._emit_changed()

    def _clear_replacement(self) -> None:
        if self._meshes.pop(str(self.mesh.currentData() or ""), None) is not None:
            self._show_mesh_state()
            self._emit_changed()

    def _show_mesh_state(self, *_args) -> None:
        target = str(self.mesh.currentData() or "")
        chosen = self._meshes.get(target)
        text = f"Replaced by {Path(chosen[0]).name}." if chosen else "The shipped mesh is kept."
        if target.endswith(".pac"):
            text += " A sail's cloth and collision belong to its shipped vertex layout; a replacement must keep it."
        self.mesh_state.setText(text)

    def _emit_changed(self, *_args) -> None:
        if not self._filling:
            self.changed.emit()

    # ------------------------------------------------------------------ reading back

    def edit(self, item_key: int = 0) -> ShipPartEdit:
        """What the tabs say, as a `ShipPartEdit`; raises `RecipeError` on a bad value."""

        stats = []
        for row in range(self.stats.rowCount()):
            level, status, shipped = self.stats.item(row, 1).data(Qt.ItemDataRole.UserRole)
            text = self.stats.item(row, 2).text().strip()
            try:
                value = int(text)
            except ValueError:
                raise RecipeError(f"Stat value {text!r} is not a whole number.") from None
            if value != shipped:
                stats.append(StatEdit(level, status, value))
        prices = []
        for row in range(self.prices.rowCount()):
            currency, shipped = self.prices.item(row, 0).data(Qt.ItemDataRole.UserRole)
            text = self.prices.item(row, 1).text().strip()
            try:
                value = int(text)
            except ValueError:
                raise RecipeError(f"Price {text!r} is not a whole number.") from None
            if value != shipped:
                prices.append(PriceEdit(currency, value))
        materials = []
        for row in range(self.materials.rowCount()):
            gimmick, file, kind = self.materials.item(row, 0).data(Qt.ItemDataRole.UserRole)
            materials.append(MaterialEdit(parameter=self.materials.item(row, 2).text(),
                                          value=self.materials.item(row, 3).text(), kind=kind, gimmick=gimmick,
                                          file=file))
        meshes = tuple(MeshSwap(target, source, sha) for target, (source, sha) in sorted(self._meshes.items()))
        shipped = set(getattr(self._part, "hulls", ()))
        hulls = tuple(key for key, box in self.hull_boxes.items()
                      if self.cross_hull.isChecked() and box.isChecked() and key not in shipped)
        shops = tuple(name for name, box in self.shop_boxes.items() if box.isEnabled() and box.isChecked())
        return ShipPartEdit(item_key=item_key, stats=tuple(stats), prices=tuple(prices), materials=tuple(materials),
                            meshes=meshes, hulls=hulls, shops=shops)
