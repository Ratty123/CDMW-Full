"""Independent socket capacity and opening costs, without changing embedded perks.

Each slot's unlock cost names its item or currency: the Material column is a searchable
picker of every key shipped items use for socket unlocks, by English name, filled off the
UI thread. The raw key column stays editable for keys no shipped item uses.
"""
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QCompleter, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QSpinBox, QTableWidget, QVBoxLayout, QWidget,
)
from cdmw.domain.new_item.authoring import SocketSlot


class SocketEditor(QWidget):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self._syncing = False
        layout = QVBoxLayout(self)
        self.customize = QCheckBox("Customize available sockets")
        self.customize.setToolTip("Off preserves the template's slots and costs. Zero slots explicitly removes capacity; selected perks remain selected.")
        layout.addWidget(self.customize)
        row = QHBoxLayout()
        row.addWidget(QLabel("Available slots:"))
        self.count = QSpinBox()
        self.count.setRange(0, 5)
        row.addWidget(self.count)
        self.experimental = QCheckBox("Experimental: up to eight slots")
        row.addWidget(self.experimental)
        layout.addLayout(row)
        self.costs = QTableWidget(0, 4)
        self.costs.setProperty("fitRows", True)
        self.costs.setHorizontalHeaderLabels(["Slot", "Material key", "Amount", "Material"])
        self.costs.setToolTip("What unlocking each socket costs: a material or currency and its amount.")
        self._choices = None
        self._lookup = controller.create_lookup_lane() if hasattr(controller, "create_lookup_lane") else None
        if self._lookup is not None:
            self._lookup.completed.connect(self._choices_ready)
        self.costs.verticalHeader().hide()
        self.costs.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.costs, 1)
        self.state = QLabel()
        self.state.setWordWrap(True)
        layout.addWidget(self.state)
        self.customize.toggled.connect(self._toggle)
        self.count.valueChanged.connect(self._resize)
        self.experimental.toggled.connect(self._experimental)
        controller.template_changed.connect(self.refresh)
        controller.plan_invalidated.connect(self._status)
        if hasattr(controller, "snapshot_ready"):
            controller.snapshot_ready.connect(self._request_choices)
        self._request_choices()
        self.refresh()

    def _request_choices(self, *_args):
        self._choices = None
        snapshot = self.controller.snapshot
        if self._lookup is None or snapshot is None:
            return
        from cdmw.services.new_item_socket_choices import socket_material_choices
        self._lookup.request(id(snapshot), lambda stop: socket_material_choices(snapshot, stop))

    def _choices_ready(self, key, choices):
        if key != id(self.controller.snapshot):
            return
        self._choices = choices
        self.refresh()

    def _material_picker(self, row, key):
        picker = QComboBox()
        picker.setEditable(True)
        picker.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        picker.setObjectName(f"socket_material_{row}")
        choices = self._choices.materials if self._choices is not None else ()
        for material, label, uses in choices:
            picker.addItem(label, material)
            picker.setItemData(picker.count() - 1, f"Used by {uses} shipped item(s) for socket unlocks. Key {material}.",
                               Qt.ItemDataRole.ToolTipRole)
        self._show_material(picker, key)
        completer = picker.completer()
        if completer is not None:
            completer.setFilterMode(Qt.MatchFlag.MatchContains)
            completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        picker.activated.connect(lambda _index, slot_row=row, combo=picker: self._material_chosen(slot_row, combo))
        return picker

    def _show_material(self, picker, key):
        if picker.currentData() == int(key):
            return
        shipped = len(self._choices.materials) if self._choices is not None else 0
        while picker.count() > shipped:  # the row for the key typed before
            picker.removeItem(picker.count() - 1)
        index = picker.findData(int(key))
        if index < 0:
            picker.addItem(f"Key {key} (no shipped socket unlock uses it)", int(key))
            index = picker.count() - 1
        picker.setCurrentIndex(index)

    def _material_chosen(self, row, picker):
        key = picker.currentData()
        edit = self.costs.cellWidget(row, 1)
        if key is not None and isinstance(edit, QLineEdit) and edit.text() != str(key):
            edit.setText(str(int(key)))

    def _template_slots(self):
        c = self.controller
        if c.snapshot is None or c.draft.template_key is None:
            return ()
        return tuple(SocketSlot(*slot) for slot in c.snapshot.row(c.draft.template_key).add_socket_materials)

    def refresh(self, *_args):
        self._syncing = True
        slots = self.controller.draft.socket_slots
        inherited = slots is None
        slots = self._template_slots() if inherited else slots
        try:
            self.customize.setChecked(not inherited)
            self.experimental.setChecked(len(slots) > 5)
            self.count.setMaximum(8 if len(slots) > 5 else 5)
            self.count.setValue(len(slots))
            self.count.setEnabled(not inherited)
            self.experimental.setEnabled(not inherited)
            self.costs.setEnabled(not inherited)
            self.costs.setRowCount(len(slots))
            for index, slot in enumerate(slots):
                self.costs.setCellWidget(index, 0, QLabel(str(index + 1)))
                for column, value in ((1, slot.material_key), (2, slot.amount)):
                    edit = QLineEdit(str(value))
                    edit.setMaxLength(20)
                    edit.setProperty("extra", slot.extra)
                    edit.textChanged.connect(self._edited)
                    self.costs.setCellWidget(index, column, edit)
                picker = self._material_picker(index, slot.material_key)
                picker.setEnabled(not inherited)
                self.costs.setCellWidget(index, 3, picker)
            self.costs.resizeColumnToContents(0)
            self.costs.resizeColumnToContents(1)
            self.costs.setColumnWidth(2, self.costs.columnWidth(1))
        finally:
            self._syncing = False
        self._status()

    def _toggle(self, checked):
        if self._syncing:
            return
        self.controller.draft.socket_slots = self._template_slots() if checked else None
        self.controller.invalidate_plan()
        self.refresh()

    def _experimental(self, checked):
        if self._syncing:
            return
        if not checked and self.count.value() > 5:
            with QSignalBlocker(self.experimental):
                self.experimental.setChecked(True)
            self.state.setText("Reduce the slot count explicitly before leaving experimental mode.")
            return
        self.count.setMaximum(8 if checked else 5)

    def _resize(self, count):
        if self._syncing:
            return
        slots = list(self.controller.draft.socket_slots or ())
        while len(slots) < count:
            prior = slots[-1] if slots else SocketSlot(1, 250)
            amount = prior.amount * 2 if prior.amount < 2000 else prior.amount + 1000
            slots.append(SocketSlot(prior.material_key, amount, prior.extra))
        self.controller.draft.socket_slots = tuple(slots[:count])
        self.controller.invalidate_plan()
        experimental = self.experimental.isChecked()
        self.refresh()
        if experimental and not self.experimental.isChecked():
            # Counting up towards six slots passes the ordinary counts first.
            with QSignalBlocker(self.experimental):
                self.experimental.setChecked(True)
            self.count.setMaximum(8)

    def _edited(self, *_args):
        if self._syncing:
            return
        def value(widget):
            try:
                return int(widget.text())
            except ValueError:
                return 0  # Invalid input is retained as an invalid draft, never as inherited data.
        self.controller.draft.socket_slots = tuple(
            SocketSlot(value(self.costs.cellWidget(i, 1)), value(self.costs.cellWidget(i, 2)),
                       int(self.costs.cellWidget(i, 1).property("extra") or 0))
            for i in range(self.costs.rowCount()))
        for row, slot in enumerate(self.controller.draft.socket_slots):
            self._show_material(self.costs.cellWidget(row, 3), slot.material_key)
        self.controller.invalidate_plan()
        self._status()

    def _status(self, *_args):
        c = self.controller
        slots = c.draft.socket_slots
        inherited = slots is None
        slots = self._template_slots() if inherited else slots
        perks = c.draft.socket_items
        perks = c.template_socket_items() if perks is None else perks
        vanilla = self._choices.vanilla_max_slots if self._choices is not None else 0
        cap = (f" Shipped items use at most {vanilla} slot(s); more is experimental and unproven in game."
               if vanilla and len(slots) > vanilla else "")
        if len(perks) > len(slots):
            self.state.setText(f"{len(perks)} selected perks need more than {len(slots)} slots. Increase capacity or remove perks explicitly." + cap)
        else:
            self.state.setText(f"{'Inherited' if inherited else 'Custom'}: {len(slots)} slots · {len(perks)} preinstalled perks" + cap)
