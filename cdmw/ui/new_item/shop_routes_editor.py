"""Save multiple reviewed shop routes from the existing shop controls."""
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QGroupBox, QHBoxLayout, QLabel, QListWidget, QPushButton, QVBoxLayout
from cdmw.domain.new_item.spec import PlacementKind


class ShopRoutesEditor(QGroupBox):
    #: The saved routes were listed again, after any change to them
    refreshed = Signal()

    def __init__(self, controller, parent=None):
        super().__init__("Shop routes", parent)
        self.controller = controller
        layout = QVBoxLayout(self)
        self.routes = QListWidget()
        row = QHBoxLayout()
        self.add = QPushButton("Add route")
        self.add.setToolTip("Save the current shop controls as another acquisition route.")
        self.add.clicked.connect(self._add)
        row.addWidget(self.add)
        self.remove = QPushButton("Remove")
        self.remove.clicked.connect(self._remove)
        row.addWidget(self.remove)
        self.single = QPushButton("Use current shop")
        self.single.setToolTip("Discard the saved route list and use only the current shop controls.")
        self.single.clicked.connect(self._single)
        row.addWidget(self.single)
        layout.addLayout(row)
        self.state = QLabel()
        self.state.setWordWrap(True)
        layout.addWidget(self.state)
        self.routes.setMinimumHeight(95)
        layout.addWidget(self.routes, 1)
        layout.addStretch(0)
        self.refresh()

    def refresh(self):
        self.routes.clear()
        selected = self.controller.draft.shop_placements
        for route in selected or ():
            entry = f" · entry {route.stock_index}" if route.stock_index is not None else ""
            self.routes.addItem(f"{route.store_name} · {route.kind.value} · {route.old_item_name or 'new entry'}{entry}")
        self.routes.setVisible(selected is not None)
        self.state.setText("The current shop controls define the route." if selected is None else
                           f"{len(selected)} saved routes will be exported. Add the current controls to include another shop.")
        self.refreshed.emit()

    def _add(self):
        from cdmw.domain.new_item.spec import Placement, UNLIMITED_STOCK

        draft = self.controller.draft
        if draft.placement_kind is PlacementKind.NONE or not str(draft.store_name or "").strip():
            self.state.setText("Choose Add or Replace and a shop first.")
            return
        route = Placement(
            kind=draft.placement_kind,
            store_name=draft.store_name,
            old_item_name=draft.old_item_name if draft.placement_kind is PlacementKind.SWAP else "",
            keep_requirement=bool(draft.keep_requirement),
            stock_count=UNLIMITED_STOCK if draft.unlimited_stock else draft.stock_count,
            stock_index=draft.stock_index if draft.placement_kind is PlacementKind.SWAP else None,
        )
        selected = tuple(self.controller.draft.shop_placements or ())
        if route in selected:
            self.state.setText("This route is already selected.")
            return
        self.controller.draft.shop_placements = (*selected, route)
        self.controller.invalidate_plan()
        self.refresh()

    def _remove(self):
        selected = list(self.controller.draft.shop_placements or ())
        index = self.routes.currentRow()
        if 0 <= index < len(selected):
            selected.pop(index)
            # Without a saved route the current shop controls decide again; an empty
            # list would keep the item out of every shop whatever they show.
            self.controller.draft.shop_placements = tuple(selected) or None
            self.controller.invalidate_plan()
            self.refresh()

    def _single(self):
        self.controller.draft.shop_placements = None
        self.controller.invalidate_plan()
        self.refresh()
