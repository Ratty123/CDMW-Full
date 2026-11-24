"""Bus Mixer: the runtime init bank's buses, with BusVolume and Volume written as a DMM loose mod."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cdmw.domain.audio.bus_mixer import (
    INIT_BANK_PATH,
    BusMixerError,
    bus_mixer_plan,
    describe_plan,
)

COLUMNS = ("Bus", "Type", "BusVolume (dB)", "Volume (dB)", "New BusVolume", "New Volume")
_NEW_COLUMNS = {4: "BusVolume", 5: "Volume"}


def _stored(value) -> str:
    return "" if value is None else f"{value:g}"


class BusMixerPage(QWidget):
    def __init__(self, studio) -> None:
        super().__init__(studio)
        self.studio = studio
        self.setObjectName("audioStudioMixerPage")
        self.view = None
        layout = QVBoxLayout(self)
        hint = QLabel(
            f"These are the game's runtime buses, read from {INIT_BANK_PATH} (the bank named Init). The "
            "soundcommon/ copy is not read by the game and is never edited. BusVolume is a bus's own gain; "
            "Volume reaches only sounds routed straight to that bus. Changes are written as a DMM loose mod; "
            "the installed game is not changed."
        )
        hint.setObjectName("HintLabel")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.status_label = QLabel("The mixer loads when this page is first shown.")
        self.status_label.setObjectName("audioStudioMixerStatus")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setObjectName("audioStudioMixerTable")
        self.table.setHorizontalHeaderLabels(list(COLUMNS))
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.reload_button = QPushButton("Reload")
        self.reload_button.setObjectName("audioStudioMixerReload")
        self.write_button = QPushButton("Write Loose Mod...")
        self.write_button.setObjectName("audioStudioMixerWrite")
        self.write_button.setEnabled(False)
        row.addWidget(self.reload_button)
        row.addStretch(1)
        row.addWidget(self.write_button)
        layout.addLayout(row)
        self.reload_button.clicked.connect(self.studio.load_mixer)
        self.write_button.clicked.connect(self._write)

    def show_loading(self) -> None:
        self.status_label.setText(f"Reading {INIT_BANK_PATH}...")
        self.write_button.setEnabled(False)

    def show_error(self, message: str) -> None:
        self.status_label.setText(message)

    def show_mixer(self, view) -> None:
        self.view = view
        rows = view.rows
        self.table.setUpdatesEnabled(False)
        self.table.setRowCount(len(rows))
        for index, bus in enumerate(rows):
            cells = ("    " * bus.depth + bus.label, bus.kind, _stored(bus.value("BusVolume")),
                     _stored(bus.value("Volume")), "", "")
            for column, text in enumerate(cells):
                cell = QTableWidgetItem(text)
                prop = _NEW_COLUMNS.get(column)
                editable = prop is not None and (bus.value(prop) is not None or prop in bus.addable)
                if not editable:
                    cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if column == 0:
                    cell.setToolTip(f"id {bus.object_id}" + (", name guessed by hash" if bus.name_source == "hash_matched" else ""))
                self.table.setItem(index, column, cell)
        self.table.resizeColumnsToContents()
        self.table.setUpdatesEnabled(True)
        named = sum(1 for bus in rows if bus.name)
        notes = " ".join(view.notes)
        self.status_label.setText(f"{len(rows):,} buses ({named:,} named). {notes}".strip())
        self.write_button.setEnabled(bool(rows))

    def pending_changes(self) -> dict:
        changes = {}
        if self.view is None:
            return changes
        for index, bus in enumerate(self.view.rows):
            for column, prop in _NEW_COLUMNS.items():
                item = self.table.item(index, column)
                text = item.text().strip() if item is not None else ""
                if text:
                    try:
                        changes[(bus.object_id, prop)] = float(text)
                    except ValueError as error:
                        raise BusMixerError(f"{prop} of {bus.label} is not a number: {text}") from error
        return changes

    def plan(self):
        return bus_mixer_plan(self.view.rows if self.view is not None else (), self.pending_changes())

    def _write(self) -> None:
        try:
            plan = self.plan()
        except BusMixerError as error:
            QMessageBox.warning(self, "Bus Mixer", str(error))
            return
        if plan.empty:
            QMessageBox.information(self, "Bus Mixer", "Nothing has been changed yet.")
            return
        self.studio.write_bank_plan(INIT_BANK_PATH, plan, describe_plan(self.view.rows, plan))


__all__ = ["COLUMNS", "BusMixerPage"]
