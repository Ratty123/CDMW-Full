"""Volume: the runtime init bank's buses as sound groups, with their BusVolume and Volume.

A change waits with the replacements at the bottom of the workspace, which exports both.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSlider,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cdmw.domain.audio.bus_mixer import (
    INIT_BANK_PATH,
    MIXER_RANGE_DB,
    BusMixerError,
    bus_mixer_plan,
    describe_plan,
)
from cdmw.ui.page_header import PANEL_GAP, new_panel
from cdmw.ui.wrapping_layout import WrappingLayout

_NEW_COLUMNS = {4: "BusVolume", 5: "Volume"}
_BUS_VOLUME_PRESETS = (("Mute", -96.0), ("-12", -12.0), ("-6", -6.0), ("-3", -3.0), ("0", 0.0), ("+3", 3.0), ("+6", 6.0))
_DIRECT_VOLUME_PRESETS = (("Mute", -96.0), ("-6", -6.0), ("0", 0.0))


def _tree_prefixes(rows) -> list[str]:
    """Return Unicode tree connector prefixes for depth-ordered `BusRow` items."""

    count = len(rows)
    if count == 0:
        return []
    has_next_sibling = [False] * count
    last_at_depth: dict[int, int] = {}
    for index, bus in enumerate(rows):
        depth = bus.depth
        for deeper in [key for key in last_at_depth if key > depth]:
            del last_at_depth[deeper]
        prev = last_at_depth.get(depth)
        if prev is not None:
            has_next_sibling[prev] = True
        last_at_depth[depth] = index

    prefixes: list[str] = []
    ancestors_open: dict[int, bool] = {}
    for index, bus in enumerate(rows):
        depth = bus.depth
        for deeper in [key for key in ancestors_open if key >= depth]:
            del ancestors_open[deeper]
        if depth <= 0:
            prefixes.append("")
        else:
            trunk = "".join("│  " if ancestors_open.get(level, False) else "   " for level in range(1, depth))
            branch = "├─ " if has_next_sibling[index] else "└─ "
            prefixes.append(f"{trunk}{branch}")
        ancestors_open[depth] = has_next_sibling[index]
    return prefixes


def _bus_route(rows, index: int) -> str:
    """Format the ancestor chain for `rows[index]` (e.g. `master audio bus › bgm › fx_bgm_login`)."""

    by_id = {bus.object_id: bus for bus in rows}
    parts: list[str] = []
    seen: set[int] = set()
    current = rows[index]
    while current is not None and current.object_id not in seen:
        seen.add(current.object_id)
        parts.append(current.label)
        current = by_id.get(current.parent_id)
    parts.reverse()
    return " › ".join(parts)


def _child_counts(rows) -> dict[int, int]:
    """Return direct child count per bus `object_id`."""

    counts: dict[int, int] = {}
    for bus in rows:
        if bus.parent_id:
            counts[bus.parent_id] = counts.get(bus.parent_id, 0) + 1
    return counts


def _format_stored(bus, prop: str) -> tuple[str, bool]:
    """Return `(display_text, is_default_or_unset)` for a stored mixer property."""

    value = bus.value(prop)
    if value is not None:
        return f"{value:g} dB", False
    if prop in bus.addable:
        return "0 dB (default)", True
    return "—", True


class _GainControl(QWidget):
    """One mixer property lane: slider, dB spinbox, quick presets, and reset."""

    value_edited = Signal(float)
    reset_requested = Signal()

    def __init__(self, title: str, subtitle: str, *, presets: tuple[tuple[str, float], ...], parent=None) -> None:
        super().__init__(parent)
        self._updating = False
        self.preset_buttons: dict[float, QPushButton] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 2)
        layout.setSpacing(4)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        self.title_label = QLabel(title)
        font = self.title_label.font()
        font.setBold(True)
        self.title_label.setFont(font)
        self.stored_label = QLabel("—")
        self.stored_label.setObjectName("HintLabel")
        self.stored_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(self.title_label)
        top.addStretch(1)
        top.addWidget(self.stored_label)
        layout.addLayout(top)

        hint = QLabel(subtitle)
        hint.setObjectName("HintLabel")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        low_db, high_db = MIXER_RANGE_DB
        controls = QHBoxLayout()
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(6)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setProperty("cleanSlider", True)
        self.slider.setRange(int(round(low_db * 2)), int(round(high_db * 2)))
        self.slider.setSingleStep(1)
        self.slider.setPageStep(6)
        self.spin = QDoubleSpinBox()
        self.spin.setProperty("cleanField", True)
        self.spin.setRange(low_db, high_db)
        self.spin.setDecimals(2)
        self.spin.setSingleStep(1.0)
        self.spin.setSuffix(" dB")
        self.spin.setFixedWidth(98)
        self.reset_button = QPushButton("Reset")
        self.reset_button.setEnabled(False)
        controls.addWidget(self.slider, 1)
        controls.addWidget(self.spin)
        controls.addWidget(self.reset_button)
        layout.addLayout(controls)

        preset_row = WrappingLayout()
        preset_row.setSpacing(4)
        for label, db_value in presets:
            button = QPushButton(label)
            button.setToolTip(f"Set to {db_value:g} dB")
            button.clicked.connect(lambda _checked=False, value=db_value: self._preset_clicked(value))
            preset_row.addWidget(button)
            self.preset_buttons[db_value] = button
        layout.addLayout(preset_row)

        self.slider.valueChanged.connect(self._on_slider_changed)
        self.spin.valueChanged.connect(self._on_spin_changed)
        self.reset_button.clicked.connect(self.reset_requested.emit)

    def _preset_clicked(self, value: float) -> None:
        if not self.spin.isEnabled():
            return
        self._set_widgets(value)
        self.value_edited.emit(value)

    def _on_slider_changed(self, ticks: int) -> None:
        if self._updating:
            return
        value = ticks / 2.0
        self._updating = True
        try:
            self.spin.blockSignals(True)
            self.spin.setValue(value)
            self.spin.blockSignals(False)
        finally:
            self._updating = False
        self.value_edited.emit(value)

    def _on_spin_changed(self, value: float) -> None:
        if self._updating:
            return
        self._updating = True
        try:
            self.slider.blockSignals(True)
            self.slider.setValue(int(round(value * 2.0)))
            self.slider.blockSignals(False)
        finally:
            self._updating = False
        self.value_edited.emit(float(value))

    def _set_widgets(self, value: float) -> None:
        low_db, high_db = MIXER_RANGE_DB
        clamped = max(low_db, min(high_db, float(value)))
        self._updating = True
        try:
            self.slider.blockSignals(True)
            self.spin.blockSignals(True)
            self.slider.setValue(int(round(clamped * 2.0)))
            self.spin.setValue(clamped)
        finally:
            self.slider.blockSignals(False)
            self.spin.blockSignals(False)
            self._updating = False

    def set_state(self, *, editable: bool, stored: float | None, pending: float | None, invalid_text: str = "") -> None:
        """Synchronize the lane's controls with the selected bus without triggering an edit."""

        for widget in (self.slider, self.spin, *self.preset_buttons.values()):
            widget.setEnabled(editable)
        if not editable:
            self._set_widgets(0.0)
            self.stored_label.setText("Cannot be changed here")
            self.reset_button.setEnabled(False)
            return

        if invalid_text:
            self.stored_label.setText(f"Invalid input: {invalid_text}")
        elif pending is not None and stored is not None:
            self.stored_label.setText(f"Stored: {stored:g} dB -> {pending:g} dB")
        elif pending is not None:
            self.stored_label.setText(f"Default: 0 dB -> add {pending:g} dB")
        elif stored is not None:
            self.stored_label.setText(f"Stored: {stored:g} dB")
        else:
            self.stored_label.setText("Default: 0 dB (will add)")

        target = pending if pending is not None else (stored if stored is not None else 0.0)
        self._set_widgets(target)
        self.reset_button.setEnabled(pending is not None or bool(invalid_text))


class BusMixerPage(QWidget):
    #: The volume changes that wait to be exported became more, fewer or different.
    changes_changed = Signal()

    def __init__(self, studio) -> None:
        super().__init__(studio)
        self.studio = studio
        self.setObjectName("audioStudioMixerPage")
        self.view = None
        self._syncing_table = False
        self._prefixes: list[str] = []
        self._routes: list[str] = []
        self._children: dict[int, int] = {}
        self._base_status_text = "The volumes load when this page is first shown."

        page = QVBoxLayout(self)
        page.setContentsMargins(0, 0, 0, 0)
        groups, layout = new_panel()
        filter_bar = WrappingLayout()
        filter_bar.setSpacing(6)
        self.filter_edit = QLineEdit()
        self.filter_edit.setObjectName("audioStudioMixerFilter")
        self.filter_edit.setMinimumWidth(220)
        self.filter_edit.setPlaceholderText("Search groups, such as bgm, sfx or voice")
        self.type_filter = QComboBox()
        self.type_filter.setObjectName("audioStudioMixerTypeFilter")
        self.type_filter.addItem("All types", "")
        self.type_filter.addItem("Audio bus", "Audio bus")
        self.type_filter.addItem("Auxiliary bus", "Auxiliary bus")
        self.named_only = QCheckBox("Named only")
        self.named_only.setObjectName("audioStudioMixerNamedOnly")
        self.named_only.setChecked(True)
        self.named_only.setToolTip("Hide the groups the game stores without a name")
        self.modified_only = QCheckBox("Changed only")
        self.modified_only.setObjectName("audioStudioMixerModifiedOnly")
        filter_bar.addWidget(self.filter_edit)
        filter_bar.addWidget(self.type_filter)
        filter_bar.addWidget(self.named_only)
        filter_bar.addWidget(self.modified_only)
        self.reload_button = QPushButton("Reload")
        self.reload_button.setObjectName("audioStudioMixerReload")
        self.reload_button.setToolTip("Read the volumes from the game again")
        filter_bar.addWidget(self.reload_button)
        layout.addLayout(filter_bar)

        self.status_label = QLabel(self._base_status_text)
        self.status_label.setObjectName("audioStudioMixerStatus")
        self.status_label.setWordWrap(True)
        self.status_label.setToolTip(
            f"The groups are the runtime buses of {INIT_BANK_PATH} (Init); soundcommon/ is ignored. BusVolume is a "
            "bus's own gain (and its child buses); Volume reaches only sounds routed straight to that bus."
        )
        layout.addWidget(self.status_label)

        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        splitter.setChildrenCollapsible(False)

        self.table = QTableWidget(0, 6)
        self.table.setObjectName("audioStudioMixerTable")
        self.table.setHorizontalHeaderLabels(
            ["Sound group", "Type", "Volume (dB)", "Own sounds (dB)", "New volume", "New own sounds"]
        )
        for column, tip in enumerate((
            "A Wwise bus, inside the group it plays through", "Audio bus or auxiliary bus",
            "BusVolume: this group and every group inside it", "Volume: only sounds played straight in this group",
            "The new BusVolume. Double-click to type one.", "The new Volume. Double-click to type one.",
        )):
            self.table.horizontalHeaderItem(column).setToolTip(tip)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col, width in ((1, 96), (2, 108), (3, 104), (4, 102), (5, 92)):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
            self.table.setColumnWidth(col, width)
        layout.addWidget(self.table, 1)
        splitter.addWidget(groups)

        inspector_pane = QWidget()
        inspector_pane.setMinimumWidth(350)
        inspector_layout = QVBoxLayout(inspector_pane)
        inspector_layout.setContentsMargins(0, 0, 0, 0)
        inspector_layout.setSpacing(PANEL_GAP)

        self.inspector_group = QGroupBox("Selected group")
        self.inspector_group.setObjectName("audioStudioMixerInspector")
        selected_layout = QVBoxLayout(self.inspector_group)
        selected_layout.setSpacing(6)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        self.bus_title_label = QLabel("Select a group on the left")
        self.bus_title_label.setObjectName("audioStudioMixerSelectedBusTitle")
        self.bus_title_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        title_font = self.bus_title_label.font()
        title_font.setBold(True)
        self.bus_title_label.setFont(title_font)
        self.bus_type_chip = QLabel("—")
        self.bus_type_chip.setObjectName("MetricChip")
        self.bus_type_chip.setProperty("chipRole", "info")
        title_row.addWidget(self.bus_title_label, 1)
        title_row.addWidget(self.bus_type_chip)
        selected_layout.addLayout(title_row)

        self.bus_meta_label = QLabel("")
        self.bus_meta_label.setObjectName("HintLabel")
        self.bus_meta_label.setWordWrap(True)
        self.bus_meta_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        selected_layout.addWidget(self.bus_meta_label)

        self.bus_volume_control = _GainControl(
            "Volume",
            "This group and every group inside it",
            presets=_BUS_VOLUME_PRESETS,
            parent=self.inspector_group,
        )
        self.bus_volume_control.setObjectName("audioStudioMixerBusVolumeControl")
        self.volume_control = _GainControl(
            "Own sounds only",
            "Only the sounds played straight in this group",
            presets=_DIRECT_VOLUME_PRESETS,
            parent=self.inspector_group,
        )
        self.volume_control.setObjectName("audioStudioMixerVolumeControl")
        selected_layout.addWidget(self.bus_volume_control)
        selected_layout.addWidget(self.volume_control)
        inspector_layout.addWidget(self.inspector_group)

        self.pending_group = QGroupBox("Changes")
        self.pending_group.setObjectName("audioStudioMixerPendingGroup")
        pending_layout = QVBoxLayout(self.pending_group)
        pending_layout.setSpacing(6)
        self.pending_empty_label = QLabel("No changes yet. Move a slider or press a dB button.")
        self.pending_empty_label.setObjectName("HintLabel")
        self.pending_empty_label.setWordWrap(True)
        self.pending_list = QListWidget()
        self.pending_list.setObjectName("audioStudioMixerPendingList")
        self.pending_list.setMinimumHeight(70)
        self.pending_list.setVisible(False)
        pending_layout.addWidget(self.pending_empty_label)
        pending_layout.addWidget(self.pending_list, 1)

        pending_buttons = QHBoxLayout()
        self.revert_bus_button = QPushButton("Undo This Group")
        self.revert_bus_button.setObjectName("audioStudioMixerRevertBus")
        self.revert_bus_button.hide()
        self.reset_all_button = QPushButton("Undo All")
        self.reset_all_button.setObjectName("audioStudioMixerResetAll")
        self.reset_all_button.setVisible(False)
        pending_buttons.addWidget(self.revert_bus_button)
        pending_buttons.addWidget(self.reset_all_button)
        pending_layout.addLayout(pending_buttons)
        inspector_layout.addWidget(self.pending_group, 1)

        splitter.addWidget(inspector_pane)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setSizes([680, 420])
        page.addWidget(splitter, 1)

        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(150)
        self._filter_timer.timeout.connect(self._apply_filter)
        self.filter_edit.textChanged.connect(lambda _text: self._filter_timer.start())
        self.type_filter.currentIndexChanged.connect(lambda _idx: self._apply_filter())
        self.named_only.toggled.connect(lambda _checked: self._apply_filter())
        self.modified_only.toggled.connect(lambda _checked: self._apply_filter())

        self.reload_button.clicked.connect(self.studio.load_mixer)
        self.table.itemSelectionChanged.connect(self._sync_inspector_from_selection)
        self.table.currentCellChanged.connect(lambda *_args: self._sync_inspector_from_selection())
        self.table.itemChanged.connect(self._on_table_item_changed)
        self.bus_volume_control.value_edited.connect(lambda value: self._apply_control_value("BusVolume", value))
        self.bus_volume_control.reset_requested.connect(lambda: self._clear_control_value("BusVolume"))
        self.volume_control.value_edited.connect(lambda value: self._apply_control_value("Volume", value))
        self.volume_control.reset_requested.connect(lambda: self._clear_control_value("Volume"))
        self.pending_list.itemClicked.connect(self._select_bus_from_pending_item)
        self.revert_bus_button.clicked.connect(self._revert_selected_bus)
        self.reset_all_button.clicked.connect(self._reset_all_changes)
        self._sync_inspector_from_selection()

    def show_loading(self) -> None:
        self._base_status_text = f"Reading {INIT_BANK_PATH}..."
        self.status_label.setText(self._base_status_text)

    def show_error(self, message: str) -> None:
        self._base_status_text = message
        self.status_label.setText(message)

    def show_mixer(self, view) -> None:
        self.view = view
        rows = view.rows
        self._prefixes = _tree_prefixes(rows)
        self._routes = [_bus_route(rows, index) for index in range(len(rows))]
        self._children = _child_counts(rows)

        muted = self.palette().placeholderText().color()
        self._syncing_table = True
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(len(rows))
            for index, bus in enumerate(rows):
                bv_text, bv_default = _format_stored(bus, "BusVolume")
                vol_text, vol_default = _format_stored(bus, "Volume")
                cells = (f"{self._prefixes[index]}{bus.label}", bus.kind, bv_text, vol_text, "", "")
                for column, text in enumerate(cells):
                    cell = QTableWidgetItem(text)
                    prop = _NEW_COLUMNS.get(column)
                    editable = prop is not None and (bus.value(prop) is not None or prop in bus.addable)
                    if not editable:
                        cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    if column >= 2:
                        cell.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                    if column == 0:
                        tip = f"id {bus.object_id}\nRoute: {self._routes[index]}"
                        if bus.name_source == "hash_matched":
                            tip += "\nName guessed by hash"
                        cell.setToolTip(tip)
                        if not bus.name:
                            cell.setForeground(muted)
                    elif (column == 2 and bv_default) or (column == 3 and vol_default):
                        cell.setForeground(muted)
                    elif column in _NEW_COLUMNS:
                        cell.setToolTip(
                            "Double-click to enter dB (-96 to 24), or use the fader on the right"
                            if editable
                            else "Cannot be changed here"
                        )
                    self.table.setItem(index, column, cell)
                self._style_row_change_state(index)
        finally:
            self.table.setUpdatesEnabled(True)
            self._syncing_table = False

        named = sum(1 for bus in rows if bus.name)
        notes = " ".join(view.notes)
        self._base_status_text = f"{len(rows):,} sound groups ({named:,} named). {notes}".strip()
        self._apply_filter()
        if rows:
            first_visible = next((row for row in range(len(rows)) if not self.table.isRowHidden(row)), 0)
            self.table.selectRow(first_visible)
        self._refresh_pending_summary()
        self._sync_inspector_from_selection()

    def _row_is_modified(self, row: int) -> bool:
        for column in _NEW_COLUMNS:
            item = self.table.item(row, column)
            if item is not None and item.text().strip():
                return True
        return False

    def _style_row_change_state(self, row: int) -> None:
        modified = self._row_is_modified(row)
        accent_fill = QColor(self.palette().highlight().color())
        accent_fill.setAlpha(55)
        highlight_brush = QBrush(accent_fill)
        clear_brush = QBrush()
        for column in range(self.table.columnCount()):
            item = self.table.item(row, column)
            if item is None:
                continue
            font = item.font()
            cell_changed = column in _NEW_COLUMNS and bool(item.text().strip())
            font.setBold((column == 0 and modified) or cell_changed)
            item.setFont(font)
            item.setBackground(highlight_brush if cell_changed or (column == 0 and modified) else clear_brush)

    def _apply_filter(self) -> None:
        if self.view is None:
            return
        needle = self.filter_edit.text().strip().casefold()
        bus_type = self.type_filter.currentData() or ""
        named_only = self.named_only.isChecked()
        modified_only = self.modified_only.isChecked()
        shown = 0
        for index, bus in enumerate(self.view.rows):
            visible = True
            if needle:
                haystack = f"{bus.object_id} {bus.label} {self._routes[index]}".casefold()
                visible = needle in haystack
            if visible and bus_type:
                visible = bus.kind == bus_type
            if visible and named_only:
                visible = bool(bus.name)
            if visible and modified_only:
                visible = self._row_is_modified(index)
            self.table.setRowHidden(index, not visible)
            if visible:
                shown += 1
        self._update_status_line(shown)

    def _update_status_line(self, shown: int | None = None, pending_count: int | None = None) -> None:
        if self.view is None:
            self.status_label.setText(self._base_status_text)
            return
        total = len(self.view.rows)
        if shown is None:
            shown = sum(1 for row in range(total) if not self.table.isRowHidden(row))
        if pending_count is None:
            try:
                plan = self.plan()
                pending_count = len(plan.values) + len(plan.properties)
            except BusMixerError:
                pending_count = 0
        prefix = f"Showing {shown:,} of " if shown != total else ""
        suffix = f" · {pending_count:,} changed" if pending_count else ""
        self.status_label.setText(f"{prefix}{self._base_status_text}{suffix}")

    def _selected_row_index(self) -> int:
        if self.view is None:
            return -1
        row = self.table.currentRow()
        if 0 <= row < len(self.view.rows):
            return row
        return -1

    def _read_cell_float(self, row: int, column: int) -> tuple[float | None, str]:
        item = self.table.item(row, column)
        text = item.text().strip() if item is not None else ""
        if not text:
            return None, ""
        try:
            return float(text), ""
        except ValueError:
            return None, text

    def _sync_inspector_from_selection(self) -> None:
        row = self._selected_row_index()
        if row < 0 or self.view is None:
            self.bus_title_label.setText("Select a group on the left")
            self.bus_type_chip.setText("—")
            self.bus_meta_label.setText("")
            self.bus_volume_control.set_state(editable=False, stored=None, pending=None)
            self.volume_control.set_state(editable=False, stored=None, pending=None)
            self.revert_bus_button.setVisible(False)
            return

        bus = self.view.rows[row]
        self.bus_title_label.setText(bus.label)
        self.bus_type_chip.setText(bus.kind)
        children = self._children.get(bus.object_id, 0)
        meta_parts = [f"ID {bus.object_id}", f"Route: {self._routes[row]}"]
        if children:
            meta_parts.append(f"{children:,} group" + ("s" if children != 1 else "") + " inside")
        if bus.name_source == "hash_matched":
            meta_parts.append("name guessed by hash")
        self.bus_meta_label.setText(" · ".join(meta_parts))

        bv_editable = bus.value("BusVolume") is not None or "BusVolume" in bus.addable
        vol_editable = bus.value("Volume") is not None or "Volume" in bus.addable
        bv_pending, bv_bad = self._read_cell_float(row, 4)
        vol_pending, vol_bad = self._read_cell_float(row, 5)
        self.bus_volume_control.set_state(
            editable=bv_editable, stored=bus.value("BusVolume"), pending=bv_pending, invalid_text=bv_bad
        )
        self.volume_control.set_state(
            editable=vol_editable, stored=bus.value("Volume"), pending=vol_pending, invalid_text=vol_bad
        )
        self.revert_bus_button.setVisible(self._row_is_modified(row))

    def _set_cell_text(self, row: int, column: int, text: str) -> None:
        item = self.table.item(row, column)
        if item is None:
            return
        self._syncing_table = True
        try:
            item.setText(text)
            self._style_row_change_state(row)
        finally:
            self._syncing_table = False

    def _apply_control_value(self, prop: str, value: float) -> None:
        row = self._selected_row_index()
        if row < 0 or self.view is None:
            return
        bus = self.view.rows[row]
        column = 4 if prop == "BusVolume" else 5
        stored = bus.value(prop)
        text = "" if (stored is not None and abs(float(value) - stored) < 1e-6) else f"{float(value):g}"
        self._set_cell_text(row, column, text)
        if self.modified_only.isChecked():
            self._apply_filter()
        self._sync_inspector_from_selection()
        self._refresh_pending_summary()

    def _clear_control_value(self, prop: str) -> None:
        row = self._selected_row_index()
        if row < 0 or self.view is None:
            return
        column = 4 if prop == "BusVolume" else 5
        self._set_cell_text(row, column, "")
        if self.modified_only.isChecked():
            self._apply_filter()
        self._sync_inspector_from_selection()
        self._refresh_pending_summary()

    def _on_table_item_changed(self, item: QTableWidgetItem) -> None:
        if self._syncing_table or item.column() not in _NEW_COLUMNS:
            return
        self._syncing_table = True
        try:
            self._style_row_change_state(item.row())
        finally:
            self._syncing_table = False
        if self.modified_only.isChecked():
            self._apply_filter()
        if item.row() == self.table.currentRow():
            self._sync_inspector_from_selection()
        self._refresh_pending_summary()

    def _refresh_pending_summary(self) -> None:
        self._show_pending_summary()
        self.changes_changed.emit()

    def _show_pending_summary(self) -> None:
        if self.view is None:
            self.pending_group.setTitle("Changes")
            self.pending_list.clear()
            self.pending_list.setVisible(False)
            self.pending_empty_label.setVisible(True)
            self.reset_all_button.setVisible(False)
            self.revert_bus_button.setVisible(False)
            return

        try:
            plan = self.plan()
            lines = describe_plan(self.view.rows, plan)
        except BusMixerError as error:
            self.pending_group.setTitle("Changes (check input)")
            self.pending_list.clear()
            self.pending_list.setVisible(False)
            self.pending_empty_label.setText(str(error))
            self.pending_empty_label.setVisible(True)
            self.reset_all_button.setVisible(True)
            self.revert_bus_button.setVisible(self._row_is_modified(self._selected_row_index()))
            self._update_status_line(pending_count=0)
            return

        self.pending_list.clear()
        edits = list(plan.values) + list(plan.properties)
        for edit, line in zip(edits, lines):
            item = QListWidgetItem(line)
            item.setData(Qt.ItemDataRole.UserRole, edit.object_id)
            self.pending_list.addItem(item)

        has_changes = bool(lines)
        self.pending_group.setTitle(f"Changes ({len(lines)})" if has_changes else "Changes")
        self.pending_list.setVisible(has_changes)
        self.pending_empty_label.setVisible(not has_changes)
        if not has_changes:
            self.pending_empty_label.setText("No changes yet. Move a slider or press a dB button.")
        self.reset_all_button.setVisible(has_changes)
        selected = self._selected_row_index()
        self.revert_bus_button.setVisible(selected >= 0 and self._row_is_modified(selected))
        self._update_status_line(pending_count=len(lines))

    def _select_bus_from_pending_item(self, item: QListWidgetItem) -> None:
        if self.view is None or item is None:
            return
        target_id = item.data(Qt.ItemDataRole.UserRole)
        for index, bus in enumerate(self.view.rows):
            if bus.object_id == target_id:
                if self.table.isRowHidden(index):
                    self.table.setRowHidden(index, False)
                self.table.selectRow(index)
                self.table.scrollToItem(self.table.item(index, 0))
                break

    def _revert_selected_bus(self) -> None:
        row = self._selected_row_index()
        if row < 0 or self.view is None:
            return
        self._syncing_table = True
        try:
            for column in _NEW_COLUMNS:
                item = self.table.item(row, column)
                if item is not None:
                    item.setText("")
            self._style_row_change_state(row)
        finally:
            self._syncing_table = False
        if self.modified_only.isChecked():
            self._apply_filter()
        self._sync_inspector_from_selection()
        self._refresh_pending_summary()

    def _reset_all_changes(self) -> None:
        if self.view is None:
            return
        self._syncing_table = True
        self.table.setUpdatesEnabled(False)
        try:
            for row in range(len(self.view.rows)):
                for column in _NEW_COLUMNS:
                    item = self.table.item(row, column)
                    if item is not None:
                        item.setText("")
                self._style_row_change_state(row)
        finally:
            self.table.setUpdatesEnabled(True)
            self._syncing_table = False
        if self.modified_only.isChecked():
            self._apply_filter()
        self._sync_inspector_from_selection()
        self._refresh_pending_summary()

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

    def change_count(self) -> int:
        """How many New cells hold something, valid or not."""

        if self.view is None:
            return 0
        return sum(1 for row in range(len(self.view.rows)) for column in _NEW_COLUMNS
                   if (item := self.table.item(row, column)) is not None and item.text().strip())

    def waiting_plan(self):
        """(plan, its description lines) of the changes made here, or None when there are none."""

        plan = self.plan()
        return None if plan.empty else (plan, describe_plan(self.view.rows, plan))


__all__ = ["BusMixerPage"]
