"""Pick a game table, a row and a whitelisted value, and collect the changes for a mod.

The widget only edits a list of `TableFieldEdit`s; loading a table and writing a mod
belong to its host (Create New Item's controller, or Archive Browser's dialog), which run
that work off the UI thread and hand the loaded `TableEditIndex` back through `set_index`.
Standard widgets only, so Create New Item's Rust interface projects it unchanged.
"""

from __future__ import annotations

import math

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QFrame, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QProgressBar, QPushButton, QSplitter, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from cdmw.core.dye_material_tags import DYE_TABLE, MATERIALS, is_tag_target, tag_label, tag_scope
from cdmw.core.static_table_records import DECODED_TABLES, TableFieldEdit, editable_kinds
from cdmw.domain.game_tables.value_codec import (
    RAW_MODES_BY_WIDTH,
    RAW_MODE_LABELS,
    encode_raw,
    format_number,
    format_raw_value,
    interpret_raw,
)
from cdmw.services.active_ui_translation import translate_active_ui_text
from cdmw.ui.new_item.ui_kit import EDIT, WARN, tone_color
from cdmw.ui.table_coherence import fit_resizable_columns

ROW_LIMIT = 500
PENDING_DISPLAY_LIMIT = 500
_KEY_ROLE = Qt.UserRole
NO_DYE_ROW_TEXT = "No matching dye record. Clear the filter to browse other models."
NO_DYE_TAG_TEXT = "This model has no active cloth, leather or metal tags."


class _CardFrame(QFrame):
    """Titleless surface card preserving `.title()`/`.setTitle()` for host updates and tests."""

    def __init__(self, title: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("surfaceCard", True)
        self._title = title

    def setTitle(self, title: str) -> None:
        self._title = str(title)

    def title(self) -> str:
        return self._title


#: Speed Tuning's tables (experimental); offered in Edit Game Table Values, not in Create New Item.
SPEED_TABLES = ("aimovespeedinfo", "gimmickinfo")
#: The tables Create New Item offers (`include_speed=False`); see `new_item_table_edits.NEW_ITEM_TABLES`.
NEW_ITEM_TABLES = ("characterinfo", "dropsetinfo", "gameplayvariableinfo", "inventory", "mercenaryinfo", "skill",
                   "wantedinfo")


def table_names(*, include_speed: bool = True, include_all_decoded: bool = False) -> dict[str, str]:
    names = {
        DYE_TABLE: translate_active_ui_text("Dye materials"),
        "characterinfo": translate_active_ui_text("Characters and NPCs"),
        "dropsetinfo": translate_active_ui_text("Drop sets (loot)"),
        "gameplayvariableinfo": translate_active_ui_text("Gameplay switches"),
        "inventory": translate_active_ui_text("Inventories and bags"),
        "mercenaryinfo": translate_active_ui_text("Mercenaries and pets"),
        "skill": translate_active_ui_text("Skills"),
        "wantedinfo": translate_active_ui_text("Bounties"),
        "aimovespeedinfo": translate_active_ui_text("AI movement speeds (experimental)"),
        "gimmickinfo": translate_active_ui_text("Gimmicks (experimental)"),
        "iteminfo": translate_active_ui_text("Items"),
        "storeinfo": translate_active_ui_text("Shops"),
        "buffinfo": translate_active_ui_text("Buffs"),
        "statusinfo": translate_active_ui_text("Status values"),
        "statchangeinfo": translate_active_ui_text("Stat changes"),
        "skilltreeinfo": translate_active_ui_text("Skill trees"),
        "vehicleinfo": translate_active_ui_text("Vehicles and mounts"),
        "royalsupply": translate_active_ui_text("Royal supply"),
        "houseinfo": translate_active_ui_text("Houses"),
    }
    if not include_speed:
        names = {kind: label for kind, label in names.items() if kind in NEW_ITEM_TABLES}
    elif include_all_decoded:
        for kind in sorted(DECODED_TABLES):
            names.setdefault(kind, kind)
    return names


def _field_names() -> dict[str, str]:
    return {
        "_defaultSlotCount": translate_active_ui_text("Starting slots"),
        "_maxSlotCount": translate_active_ui_text("Maximum slots"),
        "_maxLevel": translate_active_ui_text("Maximum level"),
        "_cooltime": translate_active_ui_text("Cooldown (raw)"),
        "_allowSkillWithLowResource": translate_active_ui_text("Usable with low resource"),
        "_increasePrice": translate_active_ui_text("Bounty increase"),
        "_defaultLimitHireCount": translate_active_ui_text("Hire limit"),
        "_maxLimitHireCount": translate_active_ui_text("Hire limit ceiling"),
        "_defaultLimitSummonCount": translate_active_ui_text("Summon limit"),
        "_characterScale": translate_active_ui_text("Model scale"),
        "_callMercenaryCoolTime": translate_active_ui_text("Companion call cooldown (raw)"),
        "_initialVariable": translate_active_ui_text("Starts switched on"),
        "_percent": translate_active_ui_text("drop chance"),
        "_minValue": translate_active_ui_text("minimum quantity"),
        "_maxValue": translate_active_ui_text("maximum quantity"),
        "_deadDropPercent": translate_active_ui_text("drop chance on death"),
        "_throwDropPercent": translate_active_ui_text("drop chance when thrown"),
        "_experience": translate_active_ui_text("experience"),
        "_pushObjectSpeedRate": translate_active_ui_text("Pushed object speed rate"),
        "_targetMoveSpeed": translate_active_ui_text("move speed"),
        "_minMoveSpeed": translate_active_ui_text("minimum move speed"),
        "_maxRotationSpeed": translate_active_ui_text("turn speed"),
        "_maxStackCount": translate_active_ui_text("Maximum stack"),
        "_maxEndurance": translate_active_ui_text("Durability"),
        "_sellPercents": translate_active_ui_text("Sell share (raw)"),
        "_isFullRecoverWhenRevived": translate_active_ui_text("Refilled on revive"),
        "_isResetOnRevive": translate_active_ui_text("Reset on revive"),
        "_decreaseOnItemBroken": translate_active_ui_text("Lowered when an item breaks"),
        "_removeFogRadius": translate_active_ui_text("Fog clearing radius"),
        "_checkDistanceToGround": translate_active_ui_text("Ground check distance"),
        "_overridePlacementLimit": translate_active_ui_text("Placement limit override"),
        "_maxSharpness": translate_active_ui_text("maximum sharpness"),
        "_minPricePercent": translate_active_ui_text("lowest price share (raw)"),
        "_maxPricePercent": translate_active_ui_text("highest price share (raw)"),
        "_maxRefillCount": translate_active_ui_text("restock limit"),
        "_valuePerLevel": translate_active_ui_text("change per level (raw)"),
        "_varyStatAmount": translate_active_ui_text("resource change (raw)"),
        "_maxStatRate": translate_active_ui_text("highest stat rate"),
        "_skillLevel": translate_active_ui_text("skill level"),
        "_expandSlotCount": translate_active_ui_text("extra slots"),
        "_count": translate_active_ui_text("quantity"),
    }


def _group_names() -> dict[str, str]:
    return {
        "DropInfoData": translate_active_ui_text("Drop"),
        "CharacterEquipmentData": translate_active_ui_text("Equipment"),
        "CharacterLevelData": translate_active_ui_text("Level"),
        "AIMoveSpeedData": translate_active_ui_text("Speed entry"),
        "ItemInfo_SharpnessData": translate_active_ui_text("Sharpness"),
        "StockData": translate_active_ui_text("Stock line"),
        "GraphData": translate_active_ui_text("Level curve"),
        "UseResourceStat": translate_active_ui_text("Resource use"),
        "StatChangeRangeData": translate_active_ui_text("Range"),
        "SkillNode": translate_active_ui_text("Node"),
        "MercenaryExpandSlotData": translate_active_ui_text("Slot expansion"),
        "RoyalSupplyRandomData": translate_active_ui_text("Supply entry"),
    }


def value_label(target, owner: str = "") -> str:
    if is_tag_target(target):
        return tag_label(target, owner, slot=translate_active_ui_text("Slot"),
                         default=translate_active_ui_text("Default"), prop=translate_active_ui_text("Property"))
    fields = _field_names()
    if isinstance(target, str):
        return fields.get(target, target)
    position = " ".join(str(part + 1) for part in target if isinstance(part, int))
    group = _group_names().get(owner, owner)
    return f"{group} {position}: {fields.get(target[-1], target[-1])}"


def _material_name(choice: int) -> str:
    return (translate_active_ui_text("Cloth"), translate_active_ui_text("Leather"),
            translate_active_ui_text("Metal"))[choice]


def _same_slot(row, value):
    """Only explicit tags sharing this slot in this model's exact default/override binding."""
    return tuple(other for other in row.values if other.rule.kind == "dye_tag"
                 and tag_scope(other.target) == tag_scope(value.target))


def parse_value(rule, text: str):
    """The stored value for `text`, or ValueError naming the allowed range."""

    text = str(text).strip().replace(" ", "").replace(",", "") if rule.kind != "float32" else str(text).strip()
    if rule.kind == "float32":
        value = float(text.replace(",", "."))
        if not math.isfinite(value) or not rule.minimum <= value <= rule.maximum:
            raise ValueError(f"{rule.minimum:g} to {rule.maximum:g}")
        return value
    if rule.kind == "bool":
        lowered = text.lower()
        if lowered in ("1", "yes", "true", "on"):
            return 1
        if lowered in ("0", "no", "false", "off"):
            return 0
        raise ValueError("0 or 1")
    if not text.lstrip("-").isdigit():
        raise ValueError(f"{int(rule.minimum):,} to {int(rule.maximum):,}")
    value = int(text)
    if not rule.minimum <= value <= rule.maximum:
        raise ValueError(f"{int(rule.minimum):,} to {int(rule.maximum):,}")
    return value


class _EmptyList(QObject):
    """An empty state over a list that has no rows; the list itself stays as it is."""

    def __init__(self, table: QTableWidget, sentence: str, clear_filter) -> None:
        from cdmw.ui.empty_states import ActionEmptyState

        super().__init__(table)
        self._viewport = table.viewport()
        self.panel = ActionEmptyState(sentence, "Clear Filters", run=clear_filter, icon="search",
                                      parent=self._viewport)
        # The window's one coloured button is Write DMM Mod.
        self.panel.button.setProperty("primaryAction", False)
        self.panel.hide()
        self._viewport.installEventFilter(self)

    def show_when(self, empty: bool) -> None:
        self.panel.setGeometry(self._viewport.rect())
        self.panel.setVisible(empty)

    def eventFilter(self, _watched, event) -> bool:  # noqa: N802 - Qt override
        if event.type() == QEvent.Type.Resize:
            self.panel.setGeometry(self._viewport.rect())
        return False


class GameTablesEditor(QWidget):
    """Collects game table edits. `load_requested(table)` asks the host to load a table."""

    load_requested = Signal(str)
    edits_changed = Signal(object)
    # Includes programmatic loads. edits_changed is reserved for user changes to the draft.
    pending_refreshed = Signal()
    #: The rows the filter matches changed: the number of matches, not capped at the rows listed.
    rows_changed = Signal(int)
    #: (table, row key): a host offers "Open in Game Tables"; the editor adds no widget for it,
    #: so Create New Item's Rust interface projects this editor unchanged.
    open_in_game_tables = Signal(str, int)
    experimental_changed = Signal(bool)

    def __init__(self, parent=None, *, include_speed: bool = False, side_by_side: bool = False,
                 full_editor: bool = False, table_choice_with_rows: bool = False):
        super().__init__(parent)
        self._include_speed = include_speed
        self._full_editor = full_editor
        self._index = None
        self._row_by_key: dict[int, object] = {}
        self._shown_key = None
        self._edits: dict[tuple, TableFieldEdit] = {}
        self._labels: dict[tuple, str] = {}
        #: The class that owns a nested value, kept so a change keeps its label after another table loads.
        self._owners: dict[tuple, str] = {}
        self._row_names: dict[tuple[str, int], str] = {}
        self._raw_modes: dict[tuple, str] = {}
        self._row_display_limit = ROW_LIMIT
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(80)
        self._search_timer.timeout.connect(self._fill_rows)
        self.rows_layout = None
        self.pending_box = None
        self.experimental_toggle = None
        self.show_readonly_toggle = None
        self.field_search = None
        self.raw_mode_combo = None
        self.raw_preview_label = None
        self.show_more_rows = None
        #: What stands over the rows, or over a model's values, when the dye table has none to show.
        self.no_rows = None
        self.no_values = None
        layout = QVBoxLayout(self)
        if side_by_side:
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(6)
        intro = QLabel("Change values in existing rows of the game's tables. Their effect in game has not "
                       "been verified.")
        intro.setObjectName("HintLabel")
        intro.setWordWrap(True)
        intro.setToolTip("Only values whose storage is proven on every shipped row are offered.")
        layout.addWidget(intro)
        self.intro = intro
        self._standard_intro = intro.text()

        self.top_bar = QWidget()
        top = QHBoxLayout(self.top_bar)
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        self.table_choice_bar = QWidget(self.top_bar)
        choice_row = QHBoxLayout(self.table_choice_bar)
        choice_row.setContentsMargins(0, 0, 0, 0)
        choice_row.setSpacing(6)
        self.table_label = QLabel("Table:")
        choice_row.addWidget(self.table_label)
        self.table = QComboBox()
        curated_names = table_names(include_speed=include_speed)
        for kind, label in sorted(curated_names.items(), key=lambda item: item[1].casefold()):
            self.table.addItem(label, kind)
        if full_editor:
            extra_tables = sorted(set(DECODED_TABLES) - set(curated_names))
            if extra_tables:
                self.table.insertSeparator(self.table.count())
                for kind in extra_tables:
                    self.table.addItem(f"{kind} (experimental)", kind)
        choice_row.addWidget(self.table, 1)
        self.load = QPushButton("Load table")
        self.load.setToolTip("Read the selected table from the game's archives.")
        self.load.clicked.connect(self._request_load)
        choice_row.addWidget(self.load)
        if full_editor:
            self.experimental_toggle = QCheckBox("All safe values (Experimental)")
            self.experimental_toggle.setObjectName("tableExperimentalToggle")
            self.experimental_toggle.setToolTip(
                "Show every proven fixed-width number and switch across all 140 decoded tables. "
                "Keys, counts, and reference IDs stay read-only."
            )
            self.experimental_toggle.toggled.connect(self._on_experimental_toggled)
            choice_row.addWidget(self.experimental_toggle)
            self.show_readonly_toggle = QCheckBox("Show read-only fields")
            self.show_readonly_toggle.setObjectName("tableShowReadOnlyToggle")
            self.show_readonly_toggle.setToolTip(
                "Also list non-editable fields (text, locked IDs, nested byte sizes) for context."
            )
            self.show_readonly_toggle.toggled.connect(lambda _checked: self._fill_values())
            choice_row.addWidget(self.show_readonly_toggle)
        top.addWidget(self.table_choice_bar, 1)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter rows by name or key")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._on_search_changed)
        self.search.returnPressed.connect(self._fill_rows)
        top.addWidget(self.search, 1)
        layout.addWidget(self.top_bar)
        self.busy = QProgressBar()
        self.busy.setRange(0, 0)
        self.busy.setTextVisible(False)
        self.busy.setMaximumHeight(6)
        self.busy.setVisible(False)
        layout.addWidget(self.busy)

        self.rows = QTableWidget(0, 3)
        self.rows.setHorizontalHeaderLabels(["Key", "Name", "Copy"])
        self._configure(self.rows)
        self.rows.itemSelectionChanged.connect(self._fill_values)
        self.values = QTableWidget(0, 4)
        self.values.setHorizontalHeaderLabels(["Value", "Current", "In this mod", "About"])
        self._configure(self.values)
        self.values.itemSelectionChanged.connect(self._value_selected)

        edit = QHBoxLayout()
        edit.addWidget(QLabel("New value:"))
        if full_editor:
            self.raw_mode_combo = QComboBox()
            self.raw_mode_combo.setObjectName("tableRawModeCombo")
            self.raw_mode_combo.setToolTip("Choose how to view and enter an untyped 2-, 4-, or 8-byte raw value.")
            self.raw_mode_combo.setVisible(False)
            self.raw_mode_combo.currentIndexChanged.connect(self._on_raw_mode_changed)
            edit.addWidget(self.raw_mode_combo)
        self.value = QLineEdit()
        self.value.setPlaceholderText("Select a value above")
        self.value.returnPressed.connect(self._set_value)
        if full_editor:
            self.value.textChanged.connect(self._update_raw_preview)
        edit.addWidget(self.value, 1)
        self.dye_choice = None
        if include_speed or full_editor:
            self.dye_choice = QComboBox()
            self.dye_choice.setObjectName("dyeMaterialChoice")
            self.dye_choice.setPlaceholderText("Select a value above")
            for choice in range(len(MATERIALS)):
                self.dye_choice.addItem(_material_name(choice), choice)
            self.dye_choice.hide()
            edit.addWidget(self.dye_choice, 1)
            self.shared_slot = QCheckBox("All tags in this slot")
            self.shared_slot.setToolTip("Include the other tags in this slot for the same model and property only.")
            self.shared_slot.toggled.connect(self._update_controls)
            self.shared_slot.hide()
            edit.addWidget(self.shared_slot)
        self.set = QPushButton("Set value")
        self.set.clicked.connect(self._set_value)
        edit.addWidget(self.set)
        self.restore = QPushButton("Restore value")
        self.restore.setToolTip("Remove this mod's change to the selected value.")
        self.restore.clicked.connect(self._restore_value)
        edit.addWidget(self.restore)
        if full_editor:
            self.raw_preview_label = QLabel("")
            self.raw_preview_label.setObjectName("HintLabel")
            self.raw_preview_label.setWordWrap(True)
            self.raw_preview_label.setVisible(False)

        pending_title = QLabel("Changes in this mod:")
        self.pending = QTableWidget(0, 4)
        self.pending.setHorizontalHeaderLabels(["Table", "Row", "Value", "New value"])
        self.pending.setAccessibleDescription("Nothing is changed yet.")
        self._configure(self.pending)
        buttons = QHBoxLayout()
        self.remove = QPushButton("Remove selected change")
        self.remove.clicked.connect(self._remove_selected)
        buttons.addWidget(self.remove)
        self.pending_count_label = QLabel("")
        self.pending_count_label.setObjectName("HintLabel")
        self.pending_count_label.setVisible(False)
        buttons.addWidget(self.pending_count_label)
        buttons.addStretch(1)
        self.pending_layout = None
        if side_by_side:
            # Rows on the left, the selected row's values and this mod's changes on the right,
            # each in a clean flush surface card without redundant section banners.
            for table in (self.rows, self.values, self.pending):
                table.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            self._sync_table_row_heights()
            splitter = QSplitter(Qt.Orientation.Horizontal)
            splitter.setChildrenCollapsible(False)
            box_margins = (8, 8, 8, 8)
            rows_box = _CardFrame("Rows")
            rows_layout = QVBoxLayout(rows_box)
            rows_layout.setContentsMargins(*box_margins)
            rows_layout.setSpacing(6)
            if table_choice_with_rows:
                layout.removeWidget(self.top_bar)
                rows_layout.addWidget(self.top_bar)
            top.removeWidget(self.search)
            rows_layout.addWidget(self.search)
            rows_layout.addWidget(self.rows, 1)
            if full_editor:
                self.show_more_rows = QPushButton("Show more (+500)")
                self.show_more_rows.setObjectName("tableShowMoreRowsButton")
                self.show_more_rows.setVisible(False)
                self.show_more_rows.clicked.connect(self._show_more_matching_rows)
                rows_layout.addWidget(self.show_more_rows)
            self.message = QLabel()
            self.message.setObjectName("HintLabel")
            self.message.setWordWrap(True)
            rows_layout.addWidget(self.message)
            self.rows_layout = rows_layout
            splitter.addWidget(rows_box)
            right_splitter = QSplitter(Qt.Orientation.Vertical)
            right_splitter.setChildrenCollapsible(False)
            values_box = _CardFrame("Values")
            values_layout = QVBoxLayout(values_box)
            values_layout.setContentsMargins(*box_margins)
            values_layout.setSpacing(6)
            if full_editor:
                self.field_search = QLineEdit()
                self.field_search.setObjectName("tableFieldSearchEdit")
                self.field_search.setPlaceholderText("Filter fields by name or group")
                self.field_search.setClearButtonEnabled(True)
                self.field_search.textChanged.connect(lambda _text: self._fill_values())
                values_layout.addWidget(self.field_search)
            values_layout.addWidget(self.values, 1)
            values_layout.addLayout(edit)
            if self.raw_preview_label is not None:
                values_layout.addWidget(self.raw_preview_label)
            right_splitter.addWidget(values_box)
            pending_box = _CardFrame("Changes in this mod")
            self.pending_layout = QVBoxLayout(pending_box)
            self.pending_layout.setContentsMargins(*box_margins)
            self.pending_layout.setSpacing(6)
            pending_title.setVisible(False)
            self.pending_box = pending_box
            # Many changes can come at once here (one factor on every matching row), so several can go at once.
            self.pending.setSelectionMode(QAbstractItemView.ExtendedSelection)
            self.pending_layout.addWidget(self.pending, 1)
            self.pending_layout.addLayout(buttons)
            right_splitter.addWidget(pending_box)
            right_splitter.setStretchFactor(0, 3)
            right_splitter.setStretchFactor(1, 2)
            right_splitter.setSizes([380, 200])
            splitter.addWidget(right_splitter)
            splitter.setStretchFactor(0, 2)
            splitter.setStretchFactor(1, 3)
            rows_box.setProperty("paneWidth", 560)
            # What is done with a value stands right under the values, and the changes under that.
            self.values.setProperty("fitRows", True)
            self.pending.setProperty("fitRows", True)
            layout.addWidget(splitter, 1)
            if full_editor:
                self.no_rows = _EmptyList(self.rows, NO_DYE_ROW_TEXT, self.search.clear)
                self.no_values = _EmptyList(self.values, NO_DYE_TAG_TEXT, self.search.clear)
        else:
            # Stacked, each with its own stretch: Create New Item's Rust view gives a table room
            # only as a stretched child of a column; side by side in a row both collapse to a line.
            if full_editor:
                self.field_search = QLineEdit()
                self.field_search.setObjectName("tableFieldSearchEdit")
                self.field_search.setPlaceholderText("Filter fields by name or group")
                self.field_search.setClearButtonEnabled(True)
                self.field_search.textChanged.connect(lambda _text: self._fill_values())
                layout.addWidget(self.rows, 3)
                layout.addWidget(self.field_search)
                layout.addWidget(self.values, 2)
            else:
                layout.addWidget(self.rows, 3)
                layout.addWidget(self.values, 2)
            layout.addLayout(edit)
            if self.raw_preview_label is not None:
                layout.addWidget(self.raw_preview_label)
            layout.addWidget(pending_title)
            layout.addWidget(self.pending, 2)
            layout.addLayout(buttons)
            self.message = QLabel()
            self.message.setWordWrap(True)
            layout.addWidget(self.message)
        self._update_controls()

    @staticmethod
    def _configure(table: QTableWidget) -> None:
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setSelectionMode(QAbstractItemView.SingleSelection)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.verticalHeader().setVisible(False)
        table.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        table.setTextElideMode(Qt.ElideNone)
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)
        header.setStretchLastSection(False)

    def _sync_table_row_heights(self) -> None:
        min_height = 19 if self._full_editor else 22
        for table in (self.rows, self.values, self.pending):
            row_height = max(min_height, table.fontMetrics().height() + 7)
            table.verticalHeader().setDefaultSectionSize(row_height)

    def sync_ui_font(self, _ui_font=None, _data_font=None) -> None:
        self._sync_table_row_heights()
        for table in (self.rows, self.values, self.pending):
            if table.rowCount() > 0:
                fit_resizable_columns(table)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event is not None and event.type() in (QEvent.Type.FontChange, QEvent.Type.ApplicationFontChange):
            self._sync_table_row_heights()

    # --- host interface -------------------------------------------------------------

    def set_table_choice_visible(self, visible: bool) -> None:
        """Hide the table list and Load button when the host picks the table (Prefab Speeds)."""

        for widget in (self.table_choice_bar, self.table_label, self.table, self.load):
            widget.setVisible(visible)
        if self.search.parentWidget() is not self.top_bar:
            self.top_bar.setVisible(visible)

    def current_table(self) -> str:
        return str(self.table.currentData() or "")

    def loaded_table(self) -> str:
        return self._index.table if self._index is not None else ""

    def set_loading(self, loading: bool) -> None:
        self.load.setEnabled(not loading)
        self.busy.setVisible(loading)
        if loading:
            self.message.setText("Reading the table from the game's archives…")

    def set_index(self, index) -> None:
        """Show a loaded `TableEditIndex`."""

        previous_table = self._index.table if self._index is not None else ""
        if index.table != previous_table:
            self._row_display_limit = ROW_LIMIT
            if previous_table == DYE_TABLE and self.search.text().lower().endswith(".pac"):
                self.search.clear()
        self._index = index
        if index.table == DYE_TABLE:
            self.intro.setText(translate_active_ui_text(
                "Choose a material for an active dye channel. Slot numbers stay unchanged. "
                "Mixed materials in one slot are untested in game."))
        elif previous_table == DYE_TABLE:
            self.intro.setText(translate_active_ui_text(self._standard_intro))
        self._row_by_key = {row.key: row for row in index.rows}
        changed_labels = False
        for edit in self._edits.values():
            if edit.table == index.table:
                row = self._row_by_key.get(edit.key)
                if row is not None:
                    if row.name:
                        self._row_names[(edit.table, edit.key)] = row.name
                    label_key = (edit.table, edit.key, edit.target)
                    if label_key not in self._labels:
                        self._labels[label_key] = f"{row.name} ({row.key})"
                        changed_labels = True
                    if label_key not in self._owners and not isinstance(edit.target, str):
                        val = next((v for v in row.values if v.target == edit.target), None)
                        if val is not None and val.owner:
                            self._owners[label_key] = val.owner
                            changed_labels = True
        if changed_labels:
            self._fill_pending()
        position = self.table.findData(index.table)
        if position >= 0 and position != self.table.currentIndex():
            self.table.blockSignals(True)
            self.table.setCurrentIndex(position)
            self.table.blockSignals(False)
        locked = sum(1 for row in index.rows if not row.editable)
        text = f"{len(index.rows):,} rows loaded."
        if locked:
            text += f" {locked:,} exist only in the DLC copy, which a DMM mod cannot change."
        if index.refused:
            text += f" {index.refused:,} rows use a layout this build cannot read and are not listed."
        if self._full_editor and index.table not in editable_kinds():
            text += " Showing all proven fixed-width scalars (Experimental)."
        self.message.setText(text)
        self.load.setEnabled(True)
        self.busy.setVisible(False)
        self._fill_rows()

    def show_error(self, message: str) -> None:
        self.load.setEnabled(True)
        self.busy.setVisible(False)
        self.message.setText(str(message))

    def refresh_loaded(self) -> None:
        """Show the loaded table's own state again, after a read that was for another table."""

        if self._index is not None:
            self.set_index(self._index)

    def is_experimental(self) -> bool:
        return bool(self.experimental_toggle is not None and self.experimental_toggle.isChecked())

    def set_experimental(self, enabled: bool, *, locked: bool = False) -> None:
        if self.experimental_toggle is None:
            return
        self.experimental_toggle.blockSignals(True)
        self.experimental_toggle.setChecked(bool(enabled))
        self.experimental_toggle.setEnabled(not locked)
        self.experimental_toggle.setToolTip(
            "Non-curated tables always use All safe values (Experimental)."
            if locked
            else "Show every proven fixed-width number and switch across all 140 decoded tables. "
                 "Keys, counts, and reference IDs stay read-only."
        )
        self.experimental_toggle.blockSignals(False)

    def row_names(self) -> dict[tuple[str, int], str]:
        return dict(self._row_names)

    def _on_experimental_toggled(self, checked: bool) -> None:
        self.experimental_changed.emit(bool(checked))

    def _show_more_matching_rows(self) -> None:
        self._row_display_limit += ROW_LIMIT
        self._fill_rows()

    def edits(self) -> tuple[TableFieldEdit, ...]:
        return tuple(self._edits[key] for key in sorted(self._edits, key=lambda k: (k[0], k[1], str(k[2]))))

    def has_cloth_conversions(self) -> bool:
        """Use all pending edits, even when the edited parts are hidden by the current filter."""
        for edit in self._edits.values():
            if (edit.table != DYE_TABLE or not is_tag_target(edit.target)
                    or edit.value not in (MATERIALS.index("leather"), MATERIALS.index("metal"))):
                continue
            # A reopened multi-table mod may not have loaded its dye table yet.
            # The export worker always checks the original tag in the effective row.
            if self.loaded_table() != DYE_TABLE:
                return True
            row = self._row_by_key.get(edit.key)
            if row and row.editable and any(value.target == edit.target and value.value == MATERIALS.index("cloth")
                                           for value in row.values):
                return True
        return False

    def set_edits(self, edits) -> None:
        self._edits = {(edit.table, edit.key, edit.target): edit for edit in edits or ()}
        self._labels.clear()
        self._owners.clear()
        self._row_names.clear()
        if self._index is not None:
            for edit in self._edits.values():
                if edit.table == self._index.table:
                    row = self._row_by_key.get(edit.key)
                    if row is not None:
                        if row.name:
                            self._row_names[(edit.table, edit.key)] = row.name
                        label_key = (edit.table, edit.key, edit.target)
                        self._labels[label_key] = f"{row.name} ({row.key})"
                        if not isinstance(edit.target, str):
                            val = next((v for v in row.values if v.target == edit.target), None)
                            if val is not None and val.owner:
                                self._owners[label_key] = val.owner
        self._fill_pending()
        self._fill_values()

    def merge_edits(self, edits, labels=None, owners=None, remove=()) -> None:
        """Add or replace many changes at once and take back the ``remove`` keys; says so once.

        ``labels`` maps (table, key, target) to the row's text and ``owners`` to the class of a
        nested value, as `_set_value` records them for a single change.
        """

        for key in remove:
            self._edits.pop(tuple(key), None)
        for edit in edits or ():
            self._edits[(edit.table, edit.key, edit.target)] = edit
            if self._index is not None and self._index.table == edit.table:
                row = self._row_by_key.get(edit.key)
                if row is not None and row.name:
                    self._row_names[(edit.table, edit.key)] = row.name
        self._labels.update(labels or {})
        self._owners.update(owners or {})
        self._changed()

    def index(self):
        """The loaded `TableEditIndex`, or None."""

        return self._index

    def matching_rows(self) -> tuple:
        """Every row the filter matches, not only the ones listed."""

        if self._index is None:
            return ()
        needle = self.search.text().strip().casefold()
        if not needle:
            return tuple(self._index.rows)
        if self._index.table == DYE_TABLE:
            needle = needle.replace("\\", "/")
            if needle.endswith(".pac") and "/" in needle:
                # The shortcut must never land on a similarly named variant.
                return tuple(row for row in self._index.rows if row.model_path.casefold() == needle)
            return tuple(row for row in self._index.rows if needle in row.model_path.casefold()
                         or needle in row.name.casefold() or needle == str(row.key)
                         or any(needle in val.owner.casefold() for val in row.values))
        return tuple(
            row for row in self._index.rows
            if needle in row.name.casefold()
            or needle in str(getattr(row, "display_name", "") or "").casefold()
            or needle == str(row.key)
        )

    def filter_rows_now(self, text: str) -> None:
        """A programmatic selection needs its results before the next button press."""
        self.search.setText(text)
        if self._search_timer.isActive():
            self._fill_rows()

    def clear_index(self) -> None:
        self._search_timer.stop()
        self._index = None
        self._row_by_key = {}
        self._row_display_limit = ROW_LIMIT
        self.rows.setRowCount(0)
        self.values.setRowCount(0)
        if self.show_more_rows is not None:
            self.show_more_rows.setVisible(False)
        self._update_controls()
        self.rows_changed.emit(0)

    # --- internals ------------------------------------------------------------------

    def _on_search_changed(self, _text: str) -> None:
        self._row_display_limit = ROW_LIMIT
        if self._index is None or len(self._index.rows) <= 200:
            self._search_timer.stop()
            self._fill_rows()
        else:
            self._search_timer.start()

    def _request_load(self) -> None:
        if self.current_table():
            self.set_loading(True)
            self.load_requested.emit(self.current_table())

    def _fill_rows(self) -> None:
        self._search_timer.stop()
        if self._index is None:
            self.rows.setRowCount(0)
            if self.show_more_rows is not None:
                self.show_more_rows.setVisible(False)
            return
        matches = self.matching_rows()
        limit = self._row_display_limit if self._full_editor else ROW_LIMIT
        shown = matches[:limit]
        self.rows.setUpdatesEnabled(False)
        self.rows.blockSignals(True)
        try:
            self.rows.setRowCount(len(shown))
            for position, row in enumerate(shown):
                key = QTableWidgetItem(str(row.key))
                key.setData(_KEY_ROLE, row.key)
                self.rows.setItem(position, 0, key)
                display = str(getattr(row, "display_name", "") or "").strip()
                if display and display != row.name:
                    name_text = f"{display} ({row.name})" if row.name else display
                else:
                    name_text = row.name
                name_item = QTableWidgetItem(name_text)
                if self._index.table == DYE_TABLE:
                    name_item.setToolTip(row.model_path)
                if display and row.name and display != row.name:
                    name_item.setToolTip(f"{display}\nInternal: {row.name}\nKey: {row.key}")
                self.rows.setItem(position, 1, name_item)
                if self._full_editor:
                    copy_label = "Base" if "." not in row.layer else ("DLC Override" if row.editable else "DLC Only")
                else:
                    copy_label = "DLC" if "." in row.layer else "Base"
                copy = QTableWidgetItem(copy_label)
                if not row.editable:
                    copy.setToolTip("This row exists only in the DLC copy; a DMM mod cannot change it.")
                self.rows.setItem(position, 2, copy)
            fit_resizable_columns(self.rows)
        finally:
            self.rows.blockSignals(False)
            self.rows.setUpdatesEnabled(True)
        if self.show_more_rows is not None:
            remaining = len(matches) - len(shown)
            self.show_more_rows.setVisible(remaining > 0)
            if remaining > 0:
                step = min(ROW_LIMIT, remaining)
                self.show_more_rows.setText(f"Show more (+{step:,}; {remaining:,} remaining)")
        if len(matches) > len(shown):
            self.message.setText(f"Showing the first {len(shown):,} of {len(matches):,} matching rows; "
                                 "type more of a name to narrow them.")
        elif self._index.table == DYE_TABLE:
            if not matches:
                self.message.setText(NO_DYE_ROW_TEXT)
            elif len(matches) == 1:
                self.rows.selectRow(0)
                self.message.setText("" if matches[0].values else NO_DYE_TAG_TEXT)
            else:
                self.message.setText(f"{len(matches):,} rows loaded.")
        self._fill_values()
        if self._index.table == DYE_TABLE and len(matches) == 1 and not self.values.selectedItems():
            self.values.selectRow(0)  # One model: its first channel is ready to change.
        self.rows_changed.emit(len(matches))

    def request_open_in_game_tables(self) -> bool:
        """Ask the host to show the loaded table (at the selected row) in Game Tables."""

        table = self.loaded_table()
        if not table:
            return False
        row = self._selected_row()
        self.open_in_game_tables.emit(table, int(row.key) if row is not None else -1)
        return True

    def _selected_row(self):
        if self._index is None:
            return None
        items = self.rows.selectedItems()
        if not items:
            return None
        key = self.rows.item(items[0].row(), 0).data(_KEY_ROLE)
        return self._row_by_key.get(key)

    def _fill_values(self) -> None:
        row = self._selected_row()
        kept = None
        if row is not None and row.key == self._shown_key:
            items = self.values.selectedItems()
            kept = self.values.item(items[0].row(), 0).data(_KEY_ROLE) if items else None
        self._shown_key = None if row is None else row.key
        self._show_empty_states(row)
        field_needle = self.field_search.text().strip().casefold() if self.field_search is not None else ""
        show_readonly = bool(self._full_editor and self.show_readonly_toggle is not None
                             and self.show_readonly_toggle.isChecked())
        self.values.setUpdatesEnabled(False)
        self.values.blockSignals(True)
        try:
            self.values.setRowCount(0)
            if row is None:
                self._value_selected()
                return
            editable_rows: list[tuple[int, object, str]] = []
            for position, value in enumerate(row.values):
                owner = getattr(value, "owner", "") or ""
                label = value_label(value.target, owner) if owner or isinstance(value.target, str) else value.label
                if field_needle:
                    hay = f"{label} {value.target} {owner} {value.rule.note}".casefold()
                    if value.rule.kind == "dye_tag":
                        hay += " " + _material_name(value.value).casefold()
                    if field_needle not in hay:
                        continue
                editable_rows.append((position, value, label))

            readonly_rows = []
            if show_readonly:
                for ro in getattr(row, "readonly_fields", ()) or ():
                    if field_needle:
                        hay = f"{ro.name} {ro.shape} {ro.display}".casefold()
                        if field_needle not in hay:
                            continue
                    readonly_rows.append(ro)

            slot_materials = {}
            if self._index.table == DYE_TABLE:
                # Count the whole model. A field filter must not hide a mixed slot.
                for tag in row.values:
                    if tag.rule.kind == "dye_tag":
                        pending = self._edits.get((DYE_TABLE, row.key, tag.target))
                        slot_materials.setdefault(tag_scope(tag.target), []).append((pending or tag).value)
            self.values.setRowCount(len(editable_rows) + len(readonly_rows))
            muted = QBrush(self.palette().color(self.palette().ColorRole.PlaceholderText))
            selected_line = None
            for line, (position, value, label) in enumerate(editable_rows):
                name = QTableWidgetItem(label)
                if value.rule.kind == "dye_tag":
                    name.setToolTip(label)
                name.setData(_KEY_ROLE, position)
                self.values.setItem(line, 0, name)
                if value.rule.kind == "dye_tag":
                    current_text = _material_name(value.value)
                elif self._full_editor and value.rule.kind == "raw":
                    raw_mode = self._raw_modes.get(self._raw_mode_key(value), "uint")
                    current_text = format_raw_value(int(value.value), value.rule.width, mode=raw_mode)
                else:
                    current_text = str(value.value)
                self.values.setItem(line, 1, QTableWidgetItem(current_text))
                pending = self._edits.get((self._index.table, row.key, value.target))
                if pending is None:
                    pending_text = ""
                elif value.rule.kind == "dye_tag":
                    pending_text = _material_name(pending.value)
                elif self._full_editor and value.rule.kind == "raw":
                    raw_mode = self._raw_modes.get(self._raw_mode_key(value), "uint")
                    pending_text = format_raw_value(int(pending.value), value.rule.width, mode=raw_mode)
                else:
                    pending_text = str(pending.value)
                changed = QTableWidgetItem(pending_text)
                if pending is not None:
                    # The new value has the accent, the one it replaces steps back.
                    changed.setForeground(QBrush(QColor(tone_color(EDIT))))
                    self.values.item(line, 1).setForeground(muted)
                self.values.setItem(line, 2, changed)
                note = value.rule.note
                if value.rule.kind == "dye_tag":
                    materials = slot_materials[tag_scope(value.target)]
                    note = translate_active_ui_text("Shared slot") if len(materials) > 1 else ""
                    mixed = len(set(materials)) > 1
                    if mixed:
                        note = translate_active_ui_text("Mixed materials in this slot")
                about = QTableWidgetItem(note)
                if value.rule.kind == "dye_tag":
                    about.setToolTip(note)
                    if mixed:
                        about.setForeground(QBrush(QColor(tone_color(WARN))))
                self.values.setItem(line, 3, about)
                if kept is not None and position == kept:
                    selected_line = line

            base_line = len(editable_rows)
            for offset, ro in enumerate(readonly_rows):
                line = base_line + offset
                ro_name = QTableWidgetItem(ro.name)
                ro_name.setData(_KEY_ROLE, None)
                ro_val = QTableWidgetItem(ro.display)
                ro_mod = QTableWidgetItem("")
                ro_note = QTableWidgetItem(ro.note or f"Read-only ({ro.shape})")
                for cell_col, cell in enumerate((ro_name, ro_val, ro_mod, ro_note)):
                    cell.setForeground(muted)
                    self.values.setItem(line, cell_col, cell)

            if selected_line is not None:
                self.values.selectRow(selected_line)
            fit_resizable_columns(self.values)
        finally:
            self.values.blockSignals(False)
            self.values.setUpdatesEnabled(True)
        self._value_selected()

    def _show_empty_states(self, row) -> None:
        """Say why the dye table shows nothing, in the list that is empty, and not a second time below it."""

        if self.no_rows is None:
            return
        dye = self._index is not None and self._index.table == DYE_TABLE
        no_rows = dye and self.rows.rowCount() == 0
        no_values = dye and row is not None and not row.values
        self.no_rows.show_when(no_rows)
        self.no_values.show_when(no_values)
        self.message.setVisible(not (no_rows or no_values))

    def _selected_value(self):
        row = self._selected_row()
        items = self.values.selectedItems()
        if row is None or not items:
            return row, None
        position = self.values.item(items[0].row(), 0).data(_KEY_ROLE)
        if position is None:
            return row, None
        return row, row.values[position]

    def _raw_mode_key(self, value) -> tuple:
        target_key = value.target if isinstance(value.target, str) else (getattr(value, "owner", ""), value.target[-1])
        return (self._index.table, target_key)

    def _current_raw_mode(self, rule) -> str:
        if self.raw_mode_combo is None or self.raw_mode_combo.isHidden():
            return "uint"
        mode = str(self.raw_mode_combo.currentData() or "uint")
        modes = RAW_MODES_BY_WIDTH.get(rule.width, ("uint",))
        return mode if mode in modes else "uint"

    def _populate_raw_modes(self, row, value) -> None:
        if self.raw_mode_combo is None or self.raw_preview_label is None:
            return
        if not (self._full_editor and value is not None and value.rule.kind == "raw"
                and value.rule.width in RAW_MODES_BY_WIDTH and len(RAW_MODES_BY_WIDTH[value.rule.width]) > 1):
            self.raw_mode_combo.setVisible(False)
            self.raw_preview_label.setVisible(False)
            self.raw_preview_label.setText("")
            return
        modes = RAW_MODES_BY_WIDTH[value.rule.width]
        key = self._raw_mode_key(value)
        preferred = self._raw_modes.get(key, "uint")
        if preferred not in modes:
            preferred = "uint"
        self.raw_mode_combo.blockSignals(True)
        self.raw_mode_combo.clear()
        for mode in modes:
            self.raw_mode_combo.addItem(RAW_MODE_LABELS[mode], mode)
        idx = self.raw_mode_combo.findData(preferred)
        if idx >= 0:
            self.raw_mode_combo.setCurrentIndex(idx)
        self.raw_mode_combo.blockSignals(False)
        self.raw_mode_combo.setVisible(True)
        self.raw_preview_label.setVisible(True)

    def _on_raw_mode_changed(self, *_args) -> None:
        row, value = self._selected_value()
        if value is None or value.rule.kind != "raw" or self._index is None:
            return
        mode = self._current_raw_mode(value.rule)
        self._raw_modes[self._raw_mode_key(value)] = mode
        self._fill_values()

    def _update_raw_preview(self, *_args) -> None:
        if self.raw_preview_label is None or self.raw_mode_combo is None:
            return
        row, value = self._selected_value()
        if not (self._full_editor and value is not None and value.rule.kind == "raw"
                and not self.raw_mode_combo.isHidden()):
            self.raw_preview_label.setVisible(False)
            self.raw_preview_label.setText("")
            return
        mode = self._current_raw_mode(value.rule)
        text = self.value.text().strip()
        if not text:
            self.raw_preview_label.setText("")
            return
        try:
            packed = encode_raw(text, value.rule.width, mode)
        except ValueError as exc:
            self.raw_preview_label.setText(f"Enter a value from {exc}.")
            return
        parts = [f"Raw u{value.rule.width * 8}: {packed}"]
        for alt in RAW_MODES_BY_WIDTH[value.rule.width]:
            if alt == "uint":
                continue
            parts.append(f"{RAW_MODE_LABELS[alt]}: {format_number(interpret_raw(packed, value.rule.width, alt))}")
        self.raw_preview_label.setText(" | ".join(parts))

    def _value_selected(self) -> None:
        row, value = self._selected_value()
        self._populate_raw_modes(row, value)
        dye = value is not None and value.rule.kind == "dye_tag"
        if self.dye_choice is not None:
            # The dye table keeps its controls in place while the selection moves; what does not apply is switched off.
            dye_controls = dye or (value is None and self._index is not None and self._index.table == DYE_TABLE)
            self.value.setVisible(not dye_controls)
            self.dye_choice.setVisible(dye_controls)
            self.shared_slot.setChecked(False)
            self.shared_slot.setVisible(dye_controls)
            if not dye:
                self.dye_choice.setCurrentIndex(-1)
        if value is not None:
            pending = self._edits.get((self._index.table, row.key, value.target))
            shown_val = pending.value if pending is not None else value.value
            if dye:
                self.dye_choice.setCurrentIndex(self.dye_choice.findData(shown_val))
            elif (self._full_editor and value.rule.kind == "raw"
                    and self.raw_mode_combo is not None and not self.raw_mode_combo.isHidden()):
                mode = self._current_raw_mode(value.rule)
                self.value.setText(format_number(interpret_raw(int(shown_val), value.rule.width, mode)))
            else:
                self.value.setText(str(shown_val))
        else:
            self.value.clear()
        self._update_raw_preview()
        self._update_controls()

    def _set_value(self) -> None:
        row, value = self._selected_value()
        if value is None:
            return
        if not row.editable:
            self.message.setText("This row exists only in the DLC copy; a DMM mod cannot change it.")
            return
        if value.rule.kind == "dye_tag":
            self._change_tags(row, value, self.dye_choice.currentData())
            return
        try:
            if (self._full_editor and value.rule.kind == "raw"
                    and self.raw_mode_combo is not None and not self.raw_mode_combo.isHidden()):
                stored = encode_raw(self.value.text(), value.rule.width, self._current_raw_mode(value.rule))
            else:
                stored = parse_value(value.rule, self.value.text())
        except ValueError as exc:
            self.message.setText(f"Enter a value from {exc}.")
            return
        key = (self._index.table, row.key, value.target)
        if stored == value.value:
            self._edits.pop(key, None)
        else:
            self._edits[key] = TableFieldEdit(self._index.table, row.key, value.target, stored)
            self._labels[key] = f"{row.name} ({row.key})"
            self._owners[key] = getattr(value, "owner", "") or ""
            if row.name:
                self._row_names[(self._index.table, row.key)] = row.name
        self.message.setText("")
        self._changed()

    def _change_tags(self, row, value, choice=None) -> None:
        targets = _same_slot(row, value) if self.shared_slot.isChecked() else (value,)
        changes, labels, owners, remove = [], {}, {}, []
        for tag in targets:
            key = (DYE_TABLE, row.key, tag.target)
            if choice is None or choice == tag.value:
                remove.append(key)
            else:
                changes.append(TableFieldEdit(*key, choice))
                labels[key] = f"{row.name} ({row.key})"
                owners[key] = tag.owner
        self.merge_edits(changes, labels, owners, remove)

    def _restore_value(self) -> None:
        row, value = self._selected_value()
        if value is not None:
            if value.rule.kind == "dye_tag":
                self._change_tags(row, value)
                return
            self._edits.pop((self._index.table, row.key, value.target), None)
            if (self._full_editor and value.rule.kind == "raw"
                    and self.raw_mode_combo is not None and not self.raw_mode_combo.isHidden()):
                mode = self._current_raw_mode(value.rule)
                self.value.setText(format_number(interpret_raw(int(value.value), value.rule.width, mode)))
            else:
                self.value.setText(str(value.value))
            self._changed()

    def _remove_selected(self) -> None:
        lines = {item.row() for item in self.pending.selectedItems()}
        if lines:
            for line in lines:
                self._edits.pop(self.pending.item(line, 0).data(_KEY_ROLE), None)
            self._changed()

    def _changed(self) -> None:
        self._fill_pending()
        self._fill_values()
        self.edits_changed.emit(self.edits())

    def _fill_pending(self) -> None:
        names = table_names()
        edits = self.edits()
        shown = edits[:PENDING_DISPLAY_LIMIT]
        self.pending.setUpdatesEnabled(False)
        self.pending.blockSignals(True)
        try:
            self.pending.setRowCount(len(shown))
            for position, edit in enumerate(shown):
                key = (edit.table, edit.key, edit.target)
                table = QTableWidgetItem(names.get(edit.table, edit.table))
                table.setData(_KEY_ROLE, key)
                self.pending.setItem(position, 0, table)
                self.pending.setItem(position, 1, QTableWidgetItem(self._labels.get(key, str(edit.key))))
                self.pending.setItem(position, 2, QTableWidgetItem(value_label(edit.target, self._owner(edit))))
                text = (_material_name(edit.value) if edit.table == DYE_TABLE and is_tag_target(edit.target)
                        else str(edit.value))
                new_value = QTableWidgetItem(text)
                new_value.setForeground(QBrush(QColor(tone_color(EDIT))))
                self.pending.setItem(position, 3, new_value)
            fit_resizable_columns(self.pending)
        finally:
            self.pending.blockSignals(False)
            self.pending.setUpdatesEnabled(True)
        if self.pending_box is not None:
            self.pending_box.setTitle(f"Changes in this mod ({len(edits):,})" if edits else "Changes in this mod")
        if len(edits) > len(shown):
            self.pending_count_label.setText(f"{len(edits):,} change(s) (showing first {len(shown):,})")
        else:
            self.pending_count_label.setText(f"{len(edits):,} change(s)" if edits else "")
        self.pending_count_label.setVisible(bool(edits))
        self._update_controls()
        self.pending_refreshed.emit()

    def _owner(self, edit) -> str:
        if isinstance(edit.target, str):
            return ""
        known = self._owners.get((edit.table, edit.key, edit.target))
        if known:
            return known
        if self._index is None or self._index.table != edit.table:
            return ""
        row = self._row_by_key.get(edit.key)
        value = next((value for value in (row.values if row else ()) if value.target == edit.target), None)
        return getattr(value, "owner", "") if value is not None else ""

    def _update_controls(self) -> None:
        row, value = self._selected_value()
        usable = value is not None and row is not None and row.editable
        self.value.setEnabled(usable)
        if self.dye_choice is not None:
            self.dye_choice.setEnabled(usable)
            self.shared_slot.setEnabled(usable and value.rule.kind == "dye_tag" and len(_same_slot(row, value)) > 1)
        self.set.setEnabled(usable)
        targets = (_same_slot(row, value) if usable and value.rule.kind == "dye_tag"
                   and self.shared_slot.isChecked() else (value,))
        self.restore.setEnabled(usable and any((self._index.table, row.key, target.target) in self._edits
                                               for target in targets))
        self.remove.setEnabled(bool(self._edits))


__all__ = ["GameTablesEditor", "parse_value", "table_names", "value_label"]
