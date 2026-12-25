"""New Item Studio, step 4 (Stats, Perks & Prices).

Five visible tabs: Combat Stats & Prices (the enchant ladder, prices, stack count and
ladder curve tools), Perks, Sockets & Bonuses (mounted from the Visual Effects panel,
which keeps owning those widgets), Crafting, Repairs & Extraction and Item Rules &
Advanced (one :class:`ItemSettingsEditor`, its pages shown by group), and Game Tables /
.cdpatch. A Live Item Summary Card is docked beside them. Authoring indexes load
off-thread when a tab needs them (:mod:`cdmw.ui.new_item.authoring_autoload`).
"""

from __future__ import annotations

from typing import List, Optional, Tuple

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from cdmw.domain.new_item.stat_curves import CURVE_MODES, apply_curve
from cdmw.ui.advanced_tabs import AdvancedTabs
from cdmw.ui.new_item.controller import NewItemStudioController
from cdmw.services.active_ui_translation import translate_active_ui_text
from cdmw.ui.new_item.state import BUY_PRICE_KIND, STAT_KIND, StatGrid, scaled_grid_values, stats_summary
from cdmw.ui.new_item.collapsible_card import wrap_in_cards
from cdmw.ui.new_item.ui_kit import EDIT, WARN, NoteLabel, elided, intro_label, note, tone_color

_MAX_EXTRA_LEVELS = 8
#: how far outside the shipped range a value may sit before the note turns amber
_RANGE_SLACK = 10
#: a column label in a button, shortened so one long status name cannot widen the step
_BUTTON_LABEL_CHARS = 40
#: ItemInfo's shipped Money_Copper key; the format reader documents the money-item keys.
_COPPER_ITEM_KEY = 1


#: What the perks page needs to stand beside the stats.
_PERKS_WIDTH = 740


class Step4Tabs(AdvancedTabs):
    """Step 4's tab bar. Selecting the settings editor selects the tab that holds it."""

    def __init__(self, panel: "StatsPanel") -> None:
        super().__init__()
        self.advanced_button.setToolTip("Repairs and extraction, item rules, other game tables and .cdpatch recipes.")
        self._panel = panel

    def setCurrentWidget(self, widget) -> None:  # noqa: N802 - Qt API name
        panel = self._panel
        if widget is getattr(panel, "item_settings", None):
            widget = panel.crafting_page if panel._settings_group == "crafting" else panel.rules_page
        super().setCurrentWidget(widget)


class StatsPanel(QGroupBox):
    """A grid over the template's ladder: one row per level, one column per stat or price item.

    One draft change is one rail refresh: every edit here goes through
    :meth:`_draft_changed`, which rebuilds the grid when its shape changed and then
    invalidates the plan, and the tab refreshes its summary from that one signal. The
    tables' own per-cell signals are blocked while a rebuild fills them, because Qt
    emits one per cell and a listener validating the whole draft per signal turned a
    refill into dozens of validations.
    """

    price_state_changed = Signal()
    #: The Perks, Sockets & Bonuses tab opened; the studio mounts that page.
    gameplay_requested = Signal()

    def __init__(self, controller: NewItemStudioController, parent=None) -> None:
        super().__init__("4. Stats, Perks && Prices", parent)
        self._controller = controller
        self._grid: Optional[StatGrid] = None
        self._syncing = False
        self._table_resize_pending = False
        self._property_row = None
        self._template_properties = {}
        #: the stat keys the Add-a-stat list was last built for, so a rebuild that left the
        #: ladder's stats alone does not refill the whole list
        self._status_choice_keys: Optional[tuple] = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 8, 6, 8)
        self.experimental = NoteLabel("Experimental", WARN)
        self.experimental.setToolTip(
            "Attack, defence and similar fields are raw game values, not the damage number shown to the player. "
            "Start from the template and compare changes rather than guessing a display value."
        )
        self.carries = intro_label("")
        about = QHBoxLayout()
        about.addWidget(self.experimental)
        about.addWidget(self.carries, 1)
        layout.addLayout(about)
        tables = self.tables_splitter = QSplitter(Qt.Horizontal)
        tables.setChildrenCollapsible(False)
        self.ladder_group = self._build_ladder_group()
        self.base_group = self._build_base_group()
        tables.addWidget(self.ladder_group)
        tables.addWidget(self.base_group)
        tables.setStretchFactor(0, 3)
        tables.setStretchFactor(1, 1)
        tables.setSizes([900, 350])
        self.base_group.setProperty("paneWidth", 340)
        stats_page = QWidget()
        stats_layout = QVBoxLayout(stats_page)
        stats_layout.setContentsMargins(0, 0, 0, 0)
        stats_layout.addWidget(tables, 1)
        # Shown while the draft changes other game tables; the page itself is under Advanced.
        self.game_tables_row = QWidget()
        table_row = QHBoxLayout(self.game_tables_row)
        table_row.setContentsMargins(0, 0, 0, 0)
        self.game_tables_summary = QLabel("No other game table values are changed.")
        self.game_tables_summary.setWordWrap(True)
        table_row.addWidget(self.game_tables_summary, 1)
        self.open_game_tables = QPushButton("Game table changes…")
        self.open_game_tables.setToolTip("Also change values in other game tables, such as bag sizes, drop chances "
                                         "or skill levels. They travel with DMM mod folders.")
        table_row.addWidget(self.open_game_tables)
        stats_layout.addWidget(self.game_tables_row)
        self.game_tables_row.hide()
        self._stats_page = stats_page
        self.views = Step4Tabs(self)
        self.views.setObjectName("new_item_step4_tabs")
        # "&&" shows one "&"; a single "&" is a Qt mnemonic.
        self.views.addTab(stats_page, "Stats && Prices")
        from cdmw.ui.new_item.recipe_editor import RecipeEditor
        self.recipes = RecipeEditor(controller)
        from cdmw.ui.new_item.item_settings_editor import ItemSettingsEditor
        self.item_settings = ItemSettingsEditor(controller)
        # Perks, sockets and bonuses are owned by the Visual Effects step's panel for
        # compatibility; the studio mounts that page here the first time it is shown.
        self.gameplay_page = QWidget()
        self.gameplay_page.setObjectName("new_item_step4_gameplay")
        self.gameplay_layout = QVBoxLayout(self.gameplay_page)
        self.gameplay_layout.setContentsMargins(0, 0, 0, 0)
        self.gameplay_placeholder = QLabel("Perks, sockets and inherent bonuses load when this tab opens.")
        self.gameplay_placeholder.setWordWrap(True)
        self.gameplay_layout.addWidget(self.gameplay_placeholder)
        from cdmw.ui.new_item.fill_scroll import FillScrollArea
        # Fills the tab so the perk lists take the room a bigger window gives.
        self.gameplay_scroll = FillScrollArea()
        self.gameplay_scroll.setObjectName("new_item_step4_gameplay_scroll")
        self.gameplay_scroll.setFrameShape(QScrollArea.NoFrame)
        self.gameplay_scroll.hide()
        self.gameplay_layout.addWidget(self.gameplay_scroll, 1)
        self.views.addTab(self.gameplay_page, "Perks, Sockets && Bonuses")
        self.crafting_page = QWidget()
        self.crafting_page.setObjectName("new_item_step4_crafting")
        crafting_layout = QVBoxLayout(self.crafting_page)
        crafting_layout.setContentsMargins(0, 0, 0, 0)
        self.crafting_host = QVBoxLayout()
        crafting_layout.addLayout(self.crafting_host, 1)
        self.views.add_advanced_tab(self.crafting_page, "Repairs && Extraction")
        self.rules_page = QWidget()
        self.rules_page.setObjectName("new_item_step4_rules")
        rules_layout = QVBoxLayout(self.rules_page)
        rules_layout.setContentsMargins(0, 0, 0, 0)
        self.rules_badge = NoteLabel("Experimental: raw stored item settings. Vanilla bounds are shown where the "
                                     "archives define them; in-game effects remain unverified.", WARN)
        rules_layout.addWidget(self.rules_badge)
        self.rules_host = QVBoxLayout()
        rules_layout.addLayout(self.rules_host, 1)
        self.views.add_advanced_tab(self.rules_page, "Item Rules")
        self._settings_group = ""
        self._settings_syncing = False
        self.item_settings.pages.currentChanged.connect(self._settings_page_changed)
        self._show_settings_group("rules")
        from cdmw.ui.new_item.game_tables_editor import GameTablesEditor
        self.game_tables = GameTablesEditor(side_by_side=True, table_choice_with_rows=True)
        self.game_tables.setToolTip("Values changed in other game tables travel with DMM mod folders; "
                                    "item packages do not carry them.")
        tables_page = QWidget()
        tables_layout = QVBoxLayout(tables_page)
        tables_layout.setContentsMargins(0, 0, 0, 0)
        tables_layout.addWidget(self.game_tables, 1)
        self._game_tables_page = tables_page
        tables_layout.addWidget(self._build_companions_group())
        self.companions_card, = wrap_in_cards(tables_layout, [self.companions_group], expanded=False)
        self.views.add_advanced_tab(tables_page, "Game Tables / .cdpatch")
        self.views.currentChanged.connect(self._step4_tab_changed)
        self.open_game_tables.clicked.connect(lambda: self.views.setCurrentWidget(self._game_tables_page))
        self.game_tables.load_requested.connect(self._load_game_table)
        self.game_tables.edits_changed.connect(self._game_table_edits_changed)
        controller.authoring_index_ready.connect(self._game_table_ready)
        controller.authoring_index_failed.connect(self._game_table_failed)
        controller.snapshot_ready.connect(self.game_tables.clear_index)
        from cdmw.ui.new_item.item_summary_card import ItemSummaryCard

        self.summary_card = ItemSummaryCard(self)
        self.step4_splitter = QSplitter(Qt.Horizontal)
        self.step4_splitter.setChildrenCollapsible(False)
        self.step4_splitter.addWidget(self.views)
        self.step4_splitter.addWidget(self.summary_card)
        self.step4_splitter.setStretchFactor(0, 5)
        self.step4_splitter.setStretchFactor(1, 1)
        self.summary_card.setProperty("paneWidth", 300)
        layout.addWidget(self.step4_splitter, 1)
        self._summary_timer = QTimer(self)
        self._summary_timer.setSingleShot(True)
        self._summary_timer.setInterval(150)
        self._summary_timer.timeout.connect(self.refresh_summary)
        controller.template_changed.connect(self.rebuild)
        controller.template_changed.connect(self._summary_timer.start)
        controller.plan_invalidated.connect(self._summary_timer.start)
        from cdmw.ui.new_item.authoring_autoload import authoring_autoloader

        self.autoloader = authoring_autoloader(controller)
        self.autoloader.bind_retry_button("item-settings", self.item_settings.load)
        for editor in (self.item_settings.definition, self.item_settings.behavior):
            self.autoloader.bind_retry_button(editor.INDEX_KIND, editor.load)

    def _load_game_table(self, table: str) -> None:
        if not self._controller.start_authoring_index("game-table:" + table):
            self.game_tables.show_error("Read the game archives first, or wait for the current step to finish.")

    def _game_table_ready(self, kind: str, result) -> None:
        if kind.startswith("game-table:"):
            self.game_tables.set_index(result)

    def _game_table_failed(self, kind: str, message: str) -> None:
        if kind.startswith("game-table:"):
            self.game_tables.show_error(message)

    def _game_table_edits_changed(self, edits) -> None:
        self._controller.draft.table_edits = tuple(edits)
        self._show_game_table_count()
        self._controller.invalidate_plan()

    def _show_game_table_count(self) -> None:
        count = len(tuple(self._controller.draft.table_edits or ()))
        self.game_tables_summary.setText(
            f"{count:,} other game table value(s) are changed in this mod." if count
            else "No other game table values are changed.")
        self.game_tables_row.setVisible(bool(count))

    def _show_advanced_pages_in_use(self) -> None:
        """A draft that already changes something on an advanced page shows those pages."""

        draft = self._controller.draft
        settings = (draft.item_settings, draft.stat_settings, draft.inventory_settings,
                    draft.definition_settings, draft.behavior_settings)
        if draft.table_edits or draft.cdpatch_companions or any(value is not None for value in settings):
            self.views.set_advanced_shown(True)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_tables()

    def _fit_tables(self) -> None:
        # Reserve room for readable data columns and the actual price form, rather
        # than stacking all supported laptop widths below a fixed 1400 px threshold.
        needed = max(500, self.ladder_group.minimumSizeHint().width(), self.table.columnCount() * 100) + self.base_group.minimumSizeHint().width() + 48
        available = min(self.width(), self.parentWidget().width()) if self.parentWidget() else self.width()
        # Create New Item draws the page itself: there each column is about this wide.
        self.tables_splitter.setProperty("besideWidth", max(500, (self.table.columnCount() + 1) * 130) + 400)
        orientation = Qt.Vertical if available < needed else Qt.Horizontal
        self.tables_splitter.setOrientation(orientation)
        self._share_pages(available)

    def _share_pages(self, available: int) -> None:
        """A wide window shows the perks beside the stats instead of behind a second tab."""

        header = self.table.horizontalHeader()
        labels = [str(self.table.model().headerData(column, Qt.Horizontal) or "") for column in range(header.count())]
        # The ladder with whole headings, its level names and the price form beside it.
        ladder = 80 + sum(max(110, header.fontMetrics().horizontalAdvance(label) + 28) for label in labels)
        stats = max(int(self.tables_splitter.property("besideWidth")), ladder + int(self.base_group.property("paneWidth")) + 24)
        summary = int(self.summary_card.property("paneWidth"))
        beside = available >= stats + _PERKS_WIDTH + summary + 24
        changed = bool(self.views.property("pagesBeside")) != beside
        self.views.setProperty("pagesBeside", [stats + 8, _PERKS_WIDTH] if beside else [])
        if changed:
            self._step4_tab_changed(self.views.currentIndex())

    def _open_role(self, index: int) -> str:
        """What the open tab needs; the stats need what the perks do where those stand beside them."""

        if self.views.property("pagesBeside") and self.views.widget(index) is self._stats_page:
            return "gameplay"
        return self._tab_role(index)

    # ------------------------------------------------------------------ construction

    def _build_ladder_group(self) -> QGroupBox:
        ladder = QGroupBox("Enhancement ladder")
        ladder.setToolTip("Raw stats and the price at each enhancement level.")
        ladder_layout = QVBoxLayout(ladder)
        self.table = QTableWidget(0, 0)
        self.table.setAlternatingRowColors(True)
        self.table.setProperty("fitRows", True)
        self.table.setShowGrid(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setDefaultSectionSize(max(24, self.table.fontMetrics().height() + 8))
        self.table.setToolTip(
            "Stat columns are stored ItemInfo values: DDD is the raw attack field when this equipment has one. "
            "Price columns are currencies charged at that enhancement level."
        )
        self.table.cellChanged.connect(self._cell_changed)
        self.table.currentCellChanged.connect(self._selected_cell_changed)
        ladder_layout.addWidget(self.table, 1)
        self.selection_note = NoteLabel("")
        ladder_layout.addWidget(self.selection_note)
        quick = QHBoxLayout()
        self.one_copper_button = QPushButton("Set price to 1 Copper")
        self.one_copper_button.setToolTip(
            "Set all level and base prices to 1 and remove embedded perk price contributions using owned perk copies. Their bonuses are preserved."
        )
        self.one_copper_button.clicked.connect(self._one_copper)
        quick.addWidget(self.one_copper_button)
        self.reset_button = QPushButton("Restore this step")
        self.reset_button.setToolTip(
            "Return everything on this step to the template: stats, prices, added levels, stack size, item settings, definition, behavior and inventory settings."
        )
        self.reset_button.clicked.connect(self._reset)
        quick.addWidget(self.reset_button)
        self.advanced_toggle = QToolButton()
        self.advanced_toggle.setText("Column and level tools")
        self.advanced_toggle.setToolTip(
            "Scale or set a whole stat column, shape how a stat grows, and add stats or levels (experimental)."
        )
        self.advanced_toggle.setCheckable(True)
        self.advanced_toggle.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.advanced_toggle.setArrowType(Qt.RightArrow)
        self.advanced_toggle.setAutoRaise(True)
        self.advanced_toggle.toggled.connect(self._toggle_advanced)
        quick.addWidget(self.advanced_toggle)
        quick.addStretch(1)
        ladder_layout.addLayout(quick)
        self.advanced = self._build_advanced_group()
        self.advanced_scroll = QScrollArea()
        self.advanced_scroll.setWidgetResizable(True)
        self.advanced_scroll.setFrameShape(QScrollArea.NoFrame)
        self.advanced_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.advanced_scroll.setWidget(self.advanced)
        self.advanced_scroll.setMaximumHeight(300)
        self.advanced_scroll.setVisible(False)
        ladder_layout.addWidget(self.advanced_scroll, 1)
        return ladder

    def _build_advanced_group(self) -> QGroupBox:
        advanced = QGroupBox("Advanced and experimental editing")
        advanced_layout = QVBoxLayout(advanced)
        self.advanced_warning = NoteLabel("")
        self.advanced_warning.set_note(
            "Extreme raw values can crash the game.",
            WARN,
        )
        self.advanced_warning.setToolTip(
            "These controls write raw fields. Values far outside the range used by the game's own equipment have crashed the game when an item was bought."
        )
        advanced_layout.addWidget(self.advanced_warning)

        presets = QFormLayout()
        self.scale = QDoubleSpinBox()
        self.scale.setRange(0.01, 100.0)
        self.scale.setSingleStep(0.1)
        self.scale.setValue(1.5)
        self.scale.setPrefix("x ")
        scale_row = QHBoxLayout()
        scale_row.addWidget(self.scale)
        self.scale_button = QPushButton("Scale template stat columns")
        self.scale_button.setToolTip(
            "Multiply the template's existing raw stat values by this factor. Prices, added stats and added levels are left alone."
        )
        self.scale_button.clicked.connect(self._apply_scale)
        scale_row.addWidget(self.scale_button)
        scale_row.addStretch(1)
        presets.addRow("Relative change:", scale_row)

        self.flat = QSpinBox()
        self.flat.setRange(-2_000_000_000, 2_000_000_000)
        self.flat.setValue(0)
        flat_row = QHBoxLayout()
        flat_row.addWidget(self.flat)
        #: the button names the column it writes (see _refresh_column_actions)
        self.flat_button = QPushButton("Set selected stat column")
        self.flat_button.setToolTip(
            "Set only the selected stat column at every level. Currency columns are never changed by this action."
        )
        self.flat_button.clicked.connect(self._apply_flat)
        flat_row.addWidget(self.flat_button)
        flat_row.addStretch(1)
        presets.addRow("Exact raw value:", flat_row)

        curve_row = QHBoxLayout()
        self.curve_mode = QComboBox()
        self.curve_mode.setObjectName("new_item_ladder_curve_mode")
        for identifier, label in CURVE_MODES:
            self.curve_mode.addItem(label, identifier)
        curve_row.addWidget(self.curve_mode)
        self.curve_factor = QDoubleSpinBox()
        self.curve_factor.setObjectName("new_item_ladder_curve_factor")
        self.curve_factor.setRange(0.01, 100.0)
        self.curve_factor.setSingleStep(0.05)
        self.curve_factor.setDecimals(2)
        self.curve_factor.setValue(1.10)
        self.curve_factor.setToolTip("Used by × Factor: every level of the selected stat column is multiplied by it.")
        curve_row.addWidget(self.curve_factor)
        self.curve_button = QPushButton("Apply to selected stat column")
        self.curve_button.setObjectName("new_item_ladder_curve_apply")
        self.curve_button.setToolTip(
            "Linear, Smooth ease and Exponential rewrite the levels between the column's first and last value; "
            "× Factor multiplies every level. Raw stored values; balance is unverified in game."
        )
        self.curve_button.clicked.connect(self._apply_curve)
        curve_row.addWidget(self.curve_button)
        curve_row.addStretch(1)
        presets.addRow("Ladder curve:", curve_row)

        level_row = QHBoxLayout()
        self.add_level_button = QPushButton("Add a level")
        self.add_level_button.setToolTip("One more enhancement level, copying the last one; the least-proven part in game.")
        self.add_level_button.clicked.connect(self._add_level)
        level_row.addWidget(self.add_level_button)
        self.remove_level_button = QPushButton("Remove the last added level")
        self.remove_level_button.setToolTip("Drops the top added level and its values; the template's own levels stay.")
        self.remove_level_button.clicked.connect(self._remove_level)
        level_row.addWidget(self.remove_level_button)
        level_row.addStretch(1)
        presets.addRow("Enhancement ladder:", level_row)
        advanced_layout.addLayout(presets)

        self.own_rows = QCheckBox("Separate enhancement transitions (experimental)")
        self.own_rows.setToolTip("Off: the item enhances through the template's own transition rows, the way every in-game check so far was built. On: rows of its own are written, which no check has confirmed yet.")
        self.own_rows.toggled.connect(self._own_rows_changed)
        advanced_layout.addWidget(self.own_rows)

        add_form = QFormLayout()
        self.new_stat = QComboBox()
        self.new_stat.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.new_stat.setMinimumContentsLength(24)
        self.new_stat.setToolTip("Every status entry the game has. Entries carried by shipped equipment come first; the rest are marked unproven, since no shipped equipment row carries them.")
        add_form.addRow("Add a raw stat:", self.new_stat)
        self.new_stat_value = QSpinBox()
        self.new_stat_value.setRange(-2_000_000_000, 2_000_000_000)
        self.new_stat_value.setValue(0)
        add_form.addRow("Initial value at every level:", self.new_stat_value)
        add_buttons = QHBoxLayout()
        self.add_stat_button = QPushButton("Add column")
        self.add_stat_button.setToolTip("A new column for that stat, with that value on every level; edit the cells afterwards. The plan adds the stat to the row's stat block.")
        self.add_stat_button.clicked.connect(self._add_stat_column)
        add_buttons.addWidget(self.add_stat_button)
        #: the button names the added column it drops (see _refresh_column_actions)
        self.remove_stat_button = QPushButton("Remove column")
        self.remove_stat_button.setToolTip("Drops the named added column and its values; a column the template carries cannot be removed, only edited.")
        self.remove_stat_button.clicked.connect(self._remove_stat_column)
        add_buttons.addWidget(self.remove_stat_button)
        add_buttons.addStretch(1)
        add_form.addRow("", add_buttons)
        advanced_layout.addLayout(add_form)
        #: what the game's own rows carry for the chosen stat: a value outside that range
        #: is where an added stat goes strange in play
        self.stat_range_note = NoteLabel("")
        advanced_layout.addWidget(self.stat_range_note)
        self.new_stat.currentIndexChanged.connect(self._stat_choice_changed)
        return advanced

    def _build_base_group(self) -> QGroupBox:
        base = QGroupBox("Shop price and stack size")
        base_layout = QVBoxLayout(base)
        self.price_table = QTableWidget(0, 2)
        self.price_table.setAlternatingRowColors(True)
        self.price_table.setProperty("fitRows", True)
        self.price_table.setShowGrid(False)
        self.price_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.price_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.price_table.verticalHeader().setDefaultSectionSize(max(24, self.price_table.fontMetrics().height() + 8))
        self.price_table.setHorizontalHeaderLabels(["Money item", "Price"])
        self.price_table.setToolTip("The item's own price list, per money item; the shop's asking price is this plus the embedded perks' prices, before the level prices above.")
        self.price_table.cellChanged.connect(self._price_changed)
        base_layout.addWidget(self.price_table, 1)
        self.include_perk_prices = QCheckBox("Include perk value in shop price")
        self.include_perk_prices.setToolTip("Turn off to keep the selected perks with zero price contribution. Only this item's owned perk copies change.")
        self.include_perk_prices.toggled.connect(self._perk_prices_changed)
        base_layout.addWidget(self.include_perk_prices)
        price_action = QHBoxLayout()
        self.price_state = NoteLabel("")
        self.price_state.setVisible(False)
        price_action.addWidget(self.price_state, 1)
        self.set_copper_price_button = QPushButton("Set price to 1 Copper")
        self.set_copper_price_button.setToolTip(
            "The item's own price list, per money item; the shop's asking price is this plus the embedded perks' prices, before the level prices above."
        )
        self.set_copper_price_button.clicked.connect(self.set_copper_price)
        self.set_copper_price_button.setVisible(False)
        price_action.addWidget(self.set_copper_price_button)
        base_layout.addLayout(price_action)
        stack_form = QFormLayout()
        self.max_stack = QLineEdit()
        self.max_stack.setMaxLength(64)
        self.max_stack.setToolTip("How many fit in one inventory slot (1–18,446,744,073,709,551,615). Large counts require item.inventory version 1. Blank inherits the template.")
        self.max_stack.editingFinished.connect(self._stack_changed)
        # A count, sized like the numeric fields below rather than spanning the page.
        # The filler takes the spare width in both the Qt and the Rust layout.
        self.max_stack.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        stack_field = QWidget()
        stack_row = QHBoxLayout(stack_field)
        stack_row.setContentsMargins(0, 0, 0, 0)
        stack_row.addWidget(self.max_stack)
        stack_row.addWidget(QWidget(), 1)
        stack_form.addRow("Max stack:", stack_field)
        self.property_controls = {}
        for name, label, maximum in (("item_tier", "Tier:", 255),
                                      ("required_level", "Required level:", 0xffffffff),
                                      ("max_durability", "Max durability:", 65535)):
            # A double represents every u32 exactly; Qt's integer spinbox stops
            # at signed i32. Zero decimals also keeps native presentation exact.
            control = QDoubleSpinBox() if name == "required_level" else QSpinBox()
            if isinstance(control, QDoubleSpinBox):
                control.setDecimals(0)
            control.setRange(0, maximum)
            control.setObjectName("new_item_" + name)
            control.setToolTip("Raw game value. Returning to the template value restores inheritance. Disabled when the field layout is unknown; in-game effects are unverified.")
            control.valueChanged.connect(lambda value, field=name: self._property_changed(field, value))
            self.property_controls[name] = control
            stack_form.addRow(label, control)
        base_layout.addLayout(stack_form)
        return base

    def _toggle_advanced(self, checked: bool) -> None:
        self.advanced_scroll.setVisible(bool(checked))
        self.advanced_toggle.setArrowType(Qt.DownArrow if checked else Qt.RightArrow)
        self._fit_tables()

    # ------------------------------------------------------------------ building

    def rebuild(self, *_args) -> None:
        """Refill both tables from the draft, as one event rather than one per cell."""

        editor = getattr(self, "game_tables", None)
        if editor is not None and editor.edits() != tuple(self._controller.draft.table_edits or ()):
            editor.set_edits(self._controller.draft.table_edits)
        self._show_game_table_count()
        self._show_advanced_pages_in_use()
        if hasattr(self, "companions"):
            self.refresh_companions()
        self._grid = self._controller.stat_grid()
        self._syncing = True
        self.table.blockSignals(True)
        self.price_table.blockSignals(True)
        self.table.setUpdatesEnabled(False)
        self.price_table.setUpdatesEnabled(False)
        try:
            self._fill_tables()
        finally:
            self.table.setUpdatesEnabled(True)
            self.price_table.setUpdatesEnabled(True)
            self.table.blockSignals(False)
            self.price_table.blockSignals(False)
            self._syncing = False
        self._refresh_column_actions()
        self._refresh_stack()
        self.item_settings.rebuild()
        self._refresh_selected_cell_note(self.table.currentRow(), self.table.currentColumn())

    def showEvent(self, event) -> None:  # noqa: N802 - Qt virtual
        super().showEvent(event)
        if self._table_resize_pending:
            self._resize_tables()
        self._step4_tab_changed(self.views.currentIndex())
        self._summary_timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt virtual
        super().hideEvent(event)
        # Loads only this step wanted give the lane back to the step the author opened.
        self.autoloader.release("step4")

    # ------------------------------------------------------------------ step 4 tabs

    #: The settings editor's pages grouped under Step 4's two settings tabs.
    SETTINGS_GROUPS = {
        "crafting": ("Repairs", "Extraction"),
        "rules": ("Item rules", "Use and charges", "Price and stat amounts", "Stats and passive skills",
                  "Inventory and consumables", "Extended item definition", "Additional item behavior"),
    }
    #: Authoring indexes each Step 4 tab needs; loaded off-thread when it opens.
    TAB_INDEXES = {
        "gameplay": ("bonuses",),
        "crafting": ("item-settings",),
        "rules": ("item-settings", "item-definition", "item-behavior"),
    }

    def _tab_role(self, index: int) -> str:
        widget = self.views.widget(index)
        return {self.gameplay_page: "gameplay", self.crafting_page: "crafting",
                self.rules_page: "rules"}.get(widget, "")

    def _step4_tab_changed(self, index: int) -> None:
        role = self._open_role(index)
        if role in self.SETTINGS_GROUPS:
            self._show_settings_group(role)
        if role == "gameplay":
            self.gameplay_requested.emit()
        if self.isVisible():
            self.autoloader.want("step4", self.TAB_INDEXES.get(role, ()))

    def _show_settings_group(self, group: str) -> None:
        """Move the one settings editor under ``group``'s tab and show only that group's pages."""

        host = self.crafting_host if group == "crafting" else self.rules_host
        editor = self.item_settings
        if self._settings_group != group:
            for layout in (self.crafting_host, self.rules_host):
                if layout.indexOf(editor) >= 0:
                    layout.removeWidget(editor)
            host.addWidget(editor, 1)
            editor.show()
            self._settings_group = group
        pages = editor.pages
        titles = self.SETTINGS_GROUPS[group]
        self._settings_syncing = True
        try:
            for page in range(pages.count()):
                pages.setTabVisible(page, pages.tabText(page) in titles)
            if pages.tabText(pages.currentIndex()) not in titles:
                first = next((page for page in range(pages.count()) if pages.tabText(page) in titles), -1)
                if first >= 0:
                    pages.setCurrentIndex(first)
        finally:
            self._settings_syncing = False

    def _settings_page_changed(self, index: int) -> None:
        """A caller chose a settings page from the other group: follow it there."""

        if self._settings_syncing or index < 0:
            return
        title = self.item_settings.pages.tabText(index)
        group = next((name for name, titles in self.SETTINGS_GROUPS.items() if title in titles), "")
        if group and group != self._settings_group:
            self.views.setCurrentWidget(self.crafting_page if group == "crafting" else self.rules_page)
            self._settings_syncing = True
            try:
                self.item_settings.pages.setCurrentIndex(index)
            finally:
                self._settings_syncing = False

    def mount_gameplay(self, page: QWidget) -> None:
        """Show the perks, sockets and bonuses page under this step (once)."""

        if self.gameplay_scroll.widget() is page:
            return
        self.gameplay_placeholder.hide()
        # A scroll area keeps the perks page's size from widening the whole step.
        self.gameplay_scroll.setWidget(page)
        self.gameplay_scroll.show()
        page.show()

    # ------------------------------------------------------------------ companions

    def _build_companions_group(self) -> QGroupBox:
        group = self.companions_group = QGroupBox(".cdpatch companion rules")
        group.setObjectName("new_item_cdpatch_companions")
        group_layout = QVBoxLayout(group)
        group_layout.addWidget(intro_label(
            "Attach cdmw_cdpatch_v1 recipes that travel with this item's DMM mod as companion table edits. "
            "They are validated when attached, kept in the draft and compiled into the DMM export over the "
            "item's own table changes. Item packages cannot carry them."))
        self.companions = QListWidget()
        self.companions.setObjectName("new_item_cdpatch_companion_list")
        self.companions.setMaximumHeight(110)
        self.companions.setProperty("fitRows", True)
        group_layout.addWidget(self.companions)
        buttons = QHBoxLayout()
        self.add_companion = QPushButton("Attach .cdpatch recipe…")
        self.add_companion.clicked.connect(self._choose_companion)
        buttons.addWidget(self.add_companion)
        self.remove_companion = QPushButton("Remove")
        self.remove_companion.clicked.connect(self._remove_companion)
        buttons.addWidget(self.remove_companion)
        buttons.addStretch(1)
        group_layout.addLayout(buttons)
        self.companion_state = QLabel("")
        self.companion_state.setWordWrap(True)
        group_layout.addWidget(self.companion_state)
        return group

    def _choose_companion(self) -> None:
        from PySide6.QtWidgets import QFileDialog

        path, _filter = QFileDialog.getOpenFileName(self, self.tr("Attach .cdpatch recipe"), "",
                                                    self.tr("cdpatch recipe (*.cdpatch *.json)"))
        if path:
            self.attach_companion(path)

    def attach_companion(self, path) -> bool:
        """Validate and attach one recipe file. A small JSON read; refused recipes say why."""

        from cdmw.services.cdpatch_service import read_recipe

        try:
            recipe = read_recipe(path)
        except (OSError, ValueError) as error:
            self.companion_state.setText(f"Not attached: {error}")
            return False
        draft = self._controller.draft
        kept = tuple(item for item in draft.cdpatch_companions if item.id != recipe.id)
        draft.cdpatch_companions = (*kept, recipe)
        self._controller.invalidate_plan()
        self.refresh_companions()
        return True

    def _remove_companion(self) -> None:
        row = self.companions.currentRow()
        draft = self._controller.draft
        if 0 <= row < len(draft.cdpatch_companions):
            draft.cdpatch_companions = tuple(item for index, item in enumerate(draft.cdpatch_companions) if index != row)
            self._controller.invalidate_plan()
            self.refresh_companions()

    def refresh_companions(self) -> None:
        recipes = tuple(self._controller.draft.cdpatch_companions)
        self.companions.clear()
        for recipe in recipes:
            tables = ", ".join(sorted(recipe.tables()))
            self.companions.addItem(f"{recipe.title or recipe.id} · {len(recipe.rules)} rule(s) · {tables}")
        self.companion_state.setText(
            f"{len(recipes)} companion recipe(s) attached." if recipes else "No companion recipes attached.")
        if recipes:
            self.companions_card.set_expanded(True)
        self._summary_timer.start()

    # ------------------------------------------------------------------ summary

    def refresh_summary(self) -> None:
        from cdmw.domain.new_item.step4_rules import ItemSummary, stat_ranges

        controller, draft, grid = self._controller, self._controller.draft, self._grid
        snapshot = controller.snapshot
        row = snapshot.rows.get(draft.template_key) if snapshot is not None and draft.template_key is not None else None
        levels = (grid.level_count + draft.extra_levels) if grid is not None else 0
        ranges = ()
        if grid is not None:
            columns = [str(getattr(column, "label", "") or getattr(column, "name", "") or f"Column {index + 1}")
                       for index, column in enumerate(grid.columns)]
            stat_columns = [index for index, column in enumerate(grid.columns) if column.kind == STAT_KIND]
            values = {(level, column): self._column_values(column)[level]
                      for column in stat_columns for level in range(levels)}
            ranges = stat_ranges(columns, values, levels, stat_columns)
        slots = draft.socket_slots
        template_slots = tuple(getattr(row, "add_socket_materials", ()) or ()) if row is not None else ()
        perks = draft.socket_items if draft.socket_items is not None else tuple(controller.template_socket_items())
        bonuses = draft.equipment_bonuses
        bonus_count = sum(len(level.bonuses) for level in bonuses) if bonuses else 0
        price = None
        price_currency = ""
        price_items = tuple(getattr(grid, "price_items", ()) or ()) if grid is not None else ()
        template_prices = {key: (label, template) for key, label, template in price_items}
        if draft.price_values:
            price_key = _COPPER_ITEM_KEY if _COPPER_ITEM_KEY in draft.price_values else next(iter(draft.price_values))
            price = draft.price_values[price_key]
            if price_key in template_prices:
                price_currency = template_prices[price_key][0]
            elif snapshot is not None:
                price_currency = str(snapshot.item_names().get(price_key, "") or "")
        elif price_items:
            price_key, price_currency, price = price_items[0]
        summary = ItemSummary(
            name=(draft.display_names or {}).get("eng") or draft.internal_name,
            template=str(getattr(row, "string_key", "") or "") if row is not None else "",
            tier=draft.item_tier,
            required_level=draft.required_level,
            stat_ranges=ranges,
            levels=levels,
            sockets=len(slots) if slots is not None else len(template_slots),
            sockets_custom=slots is not None,
            perks=tuple(controller.perk_label(key) for key in perks[:8]),
            bonus_levels=sum(1 for level in bonuses if level.bonuses) if bonuses else 0,
            bonuses=bonus_count,
            price=price,
            price_currency=price_currency,
            companions=len(draft.cdpatch_companions),
            changed=self._changed_facts(),
        )
        self.summary_card.set_summary(summary)

    def _changed_facts(self) -> frozenset:
        """The summary's headings whose value is this item's own rather than the template's."""

        draft, grid = self._controller.draft, self._grid
        changed = set()
        if draft.item_tier is not None:
            changed.add("Tier")
        if draft.required_level is not None:
            changed.add("Required level")
        if draft.extra_levels:
            changed.add("Enhancement levels")
        if draft.socket_slots is not None:
            changed.add("Sockets")
        if draft.socket_items is not None:
            changed.add("Preinstalled perks")
        if draft.equipment_bonuses is not None:
            changed.add("Inherent bonuses")
        if draft.price_values:
            changed.add("Base price")
        for (level, column), value in draft.grid_values.items():
            if grid is not None and column < len(grid.columns) and value != self._template_value(level, column):
                changed.add(str(grid.columns[column].label))
        return frozenset(changed)

    def _resize_tables(self) -> None:
        """Run Qt's layout-heavy content sizing only while this step is visible."""

        grid = self._grid
        if grid is None:
            self._table_resize_pending = False
            return
        for table, rows in ((self.table, 2), (self.price_table, 1)):
            table.setMinimumHeight(
                table.horizontalHeader().height()
                + rows * table.verticalHeader().defaultSectionSize()
                + 2 * table.frameWidth() + 4
            )
        self._table_resize_pending = False

    def _fill_tables(self) -> None:
        grid = self._grid
        draft = self._controller.draft
        self.include_perk_prices.setChecked(draft.include_perk_prices)
        self.table.clear()
        if grid is None:
            self._table_resize_pending = False
            self.table.setRowCount(0)
            self.table.setColumnCount(0)
            self.price_table.setRowCount(0)
            self.carries.setText("")
            self._refresh_price_state(None)
            return
        template_stats = [column.label for column in grid.columns if column.kind == STAT_KIND and column.key not in draft.extra_stat_keys]
        added_stats = [column.label for column in grid.columns if column.kind == STAT_KIND and column.key in draft.extra_stat_keys]
        sentences = [f"Template stats: {', '.join(template_stats) or 'none'}."]
        self.carries.setToolTip("Coloured cells differ from the template; select a cell to see the exact change and shipped range.")
        if added_stats:
            sentences.append(f"Added: {', '.join(added_stats)}.")
        self.carries.setText(" ".join(sentences))
        self._refresh_status_choices()
        self.table.setColumnCount(len(grid.columns))
        self.table.setHorizontalHeaderLabels([
            f"{column.label} — raw" if column.kind == STAT_KIND else column.label.replace("Price (", "Level price (")
            for column in grid.columns
        ])
        rows = grid.level_count + draft.extra_levels
        self.table.setRowCount(rows)
        self.table.setVerticalHeaderLabels([
            f"Level {level}" if level < grid.level_count else f"Level {level} (added)" for level in range(rows)
        ])
        for level in range(rows):
            for column_index in range(len(grid.columns)):
                template = self._template_value(level, column_index)
                value = draft.grid_values.get((level, column_index), template)
                item = QTableWidgetItem("" if value is None else str(value))
                self._style_cell(item, value, template)
                self.table.setItem(level, column_index, item)
        self.price_table.setRowCount(len(grid.price_items))
        for index, (key, label, template_price) in enumerate(grid.price_items):
            name = QTableWidgetItem(label)
            name.setFlags(name.flags() & ~Qt.ItemIsEditable)
            self.price_table.setItem(index, 0, name)
            price = draft.price_values.get(key, template_price)
            price_item = QTableWidgetItem(str(price))
            self._style_cell(price_item, price, template_price)
            self.price_table.setItem(index, 1, price_item)
        row = self._controller.snapshot.row(draft.template_key) if self._controller.snapshot else None
        self._refresh_price_state(row)
        if row is not self._property_row:
            from cdmw.core.iteminfo_properties import read_item_properties
            self._template_properties = read_item_properties(row) if row is not None else {}
            self._property_row = row
        for name, control in self.property_controls.items():
            template = self._template_properties.get(name)
            value = getattr(draft, name)
            control.blockSignals(True)
            control.setValue(value if value is not None else (template[0] if template else 0))
            control.setEnabled(template is not None)
            control.blockSignals(False)
        self.own_rows.blockSignals(True)
        self.own_rows.setChecked(bool(draft.own_enhancement_rows))
        self.own_rows.blockSignals(False)
        snapshot = self._controller.snapshot
        self.own_rows.setVisible(not (snapshot and snapshot.sources and snapshot.sources.static_layout))
        self._table_resize_pending = True
        if self.isVisible():
            self._resize_tables()
        if rows and grid.columns and self.table.currentRow() < 0:
            self.table.setCurrentCell(0, 0)

    def _stat_block_editable(self) -> bool:
        draft = self._controller.draft
        snapshot = self._controller.snapshot
        if snapshot is None or draft.template_key is None:
            return False
        return snapshot.row(draft.template_key).stat_block_offset is not None

    def _refresh_price_state(self, row: object | None) -> None:
        grid = self._grid
        editable = row is not None and getattr(row, "stat_block_offset", None) is not None
        self.one_copper_button.setEnabled(editable)
        self.price_table.setEnabled(editable)
        self.table.setEnabled(editable)
        if grid is None or row is None or grid.price_items:
            self.price_state.setVisible(False)
            self.set_copper_price_button.setVisible(False)
            return
        self.price_state.set_note(
            "No shop price is set. Add one before placing the item in a shop."
            if editable
            else "This template's stat block did not decode; stats and prices cannot be edited.",
            WARN,
        )
        self.price_state.setVisible(True)
        self.set_copper_price_button.setVisible(editable)
        self.set_copper_price_button.setEnabled(editable)

    def _template_value(self, level: int, column_index: int) -> Optional[int]:
        """The template's value for a cell; an added level reads the top template level."""

        grid = self._grid
        if grid is None or not grid.template_values or column_index >= len(grid.columns):
            return None
        if level < grid.level_count:
            return grid.template_values[level][column_index]
        return grid.template_values[-1][column_index]

    @staticmethod
    def _style_cell(item: QTableWidgetItem, value: Optional[int], template: Optional[int]) -> None:
        """The accent where the cell differs from the template, with its prior value on hover."""

        changed = value is not None and value != template
        if template is None:
            item.setToolTip("The template has no value here; typing one adds it.")
        elif changed:
            item.setToolTip(f"Template: {template}")
        else:
            item.setToolTip("")
        if changed:
            changed_font = item.font()
            changed_font.setBold(True)
            item.setFont(changed_font)
            item.setForeground(QBrush(QColor(tone_color(EDIT))))
        else:
            item.setData(Qt.FontRole, None)
            item.setData(Qt.ForegroundRole, None)

    def _restyle_cell(self, table: QTableWidget, row: int, column: int, value: Optional[int], template: Optional[int]) -> None:
        """Restyle one cell in place; a rebuild for one edit re-laid the whole step."""

        item = table.item(row, column)
        if item is None:
            return
        syncing, blocked = self._syncing, table.signalsBlocked()
        self._syncing = True
        table.blockSignals(True)
        try:
            self._style_cell(item, value, template)
        finally:
            table.blockSignals(blocked)
            self._syncing = syncing

    def _restore_cell(self, table: QTableWidget, row: int, column: int, value: Optional[int]) -> None:
        """Put the last valid value back into one cell, without a rebuild."""

        item = table.item(row, column)
        if item is None:
            return
        syncing, blocked = self._syncing, table.signalsBlocked()
        self._syncing = True
        table.blockSignals(True)
        try:
            item.setText("" if value is None else str(value))
        finally:
            table.blockSignals(blocked)
            self._syncing = syncing

    def _draft_changed(self, *, rebuild: bool) -> None:
        """After the draft changed: refill the grid when its shape or many cells changed,
        then invalidate the plan. That order matters: the controller's signal is what
        refreshes the rail, and the rail reads this panel's grid."""

        if rebuild:
            self.rebuild()
        self._controller.invalidate_plan()

    # ------------------------------------------------------------------ edits

    def _cell_changed(self, level: int, column_index: int) -> None:
        if self._syncing or self._grid is None:
            return
        item = self.table.item(level, column_index)
        text = (item.text() if item is not None else "").strip()
        draft = self._controller.draft
        template = self._template_value(level, column_index)
        if not text:
            # An emptied cell goes back to the template, so show what it now holds.
            draft.grid_values.pop((level, column_index), None)
            self._restore_cell(self.table, level, column_index, template)
        else:
            try:
                draft.grid_values[(level, column_index)] = int(text)
            except ValueError:
                self._restore_cell(self.table, level, column_index, draft.grid_values.get((level, column_index), template))
                self.selection_note.set_note("This cell is not a whole number; it went back to its last valid value.", WARN)
                return
        self._restyle_cell(self.table, level, column_index, draft.grid_values.get((level, column_index), template), template)
        self._draft_changed(rebuild=False)
        self._refresh_selected_cell_note(level, column_index)

    def _selected_cell_changed(self, row: int, column: int, _old_row: int, _old_column: int) -> None:
        self._refresh_selected_cell_note(row, column)
        self._refresh_column_actions()

    def _refresh_selected_cell_note(self, level: int, column_index: int) -> None:
        """Three short lines under the grid: the cell, how it compares with the template,
        and what the game's own equipment carries for that stat."""

        grid = self._grid
        if grid is None or level < 0 or column_index < 0 or column_index >= len(grid.columns):
            self.selection_note.set_note("Select a cell to compare it with the template.", None)
            return
        column = grid.columns[column_index]
        template = self._template_value(level, column_index)
        item = self.table.item(level, column_index)
        text = (item.text() if item is not None else "").strip()
        if not text and template is None:
            self.selection_note.set_note("The template has no value here; typing one adds it.", None)
            return
        try:
            value = int(text)
        except ValueError:
            self.selection_note.set_note("This cell is not a whole number; it went back to its last valid value.", WARN)
            return
        lines: List[Tuple[str, Optional[str]]] = [note(f"Level {level} {column.label}: {value:,}", None)]
        if template is None:
            lines.append(note("Template: no value here, so this is an addition", EDIT))
        elif value == int(template):
            lines.append(note(f"Template: {int(template):,}, unchanged", None))
        else:
            delta = value - int(template)
            if int(template):
                percent = delta / abs(int(template)) * 100.0
                lines.append(note(f"Template: {int(template):,} ({delta:+,}, {percent:+.1f}%)", EDIT))
            else:
                lines.append(note(f"Template: {int(template):,} ({delta:+,})", EDIT))
        if column.kind == BUY_PRICE_KIND:
            lines.append(note("Currency, not a combat stat", None))
        else:
            measured = self._controller.status_value_range(int(column.key))
            if measured is None:
                lines.append(note("Shipped equipment: none carries this stat, so there is no range to go by", WARN))
            else:
                _entries, low, _middle, high = measured
                if value < (low / _RANGE_SLACK if low > 0 else low) or value > high * _RANGE_SLACK:
                    lines.append(note(f"Shipped equipment: {low:,} to {high:,}; this value is far outside that range", WARN))
                else:
                    lines.append(note(f"Shipped equipment: {low:,} to {high:,}", None))
            if not self.flat.hasFocus():
                self.flat.setValue(value)
        self.selection_note.set_lines(lines)

    def _refresh_column_actions(self) -> None:
        """Name the column the exact-value and remove-column buttons act on, and enable
        the ladder buttons only while they have something to do."""

        grid = self._grid
        draft = self._controller.draft
        editable = self._stat_block_editable()
        stat_column = self._selected_stat_column_index()
        if editable and grid is not None and stat_column >= 0:
            self.flat_button.setText(f"Set {elided(grid.columns[stat_column].label, _BUTTON_LABEL_CHARS)} at every level")
            self.flat_button.setEnabled(True)
        else:
            self.flat_button.setText("Set selected stat column")
            self.flat_button.setEnabled(False)
        removable = self._removable_column_index()
        if editable and grid is not None and removable >= 0:
            self.remove_stat_button.setText(f"Remove the {elided(grid.columns[removable].label, _BUTTON_LABEL_CHARS)} column")
            self.remove_stat_button.setEnabled(True)
        else:
            self.remove_stat_button.setText("Remove column")
            self.remove_stat_button.setEnabled(False)
        has_ladder = editable and grid is not None and bool(grid.level_count)
        self.scale_button.setEnabled(has_ladder)
        self.add_level_button.setEnabled(has_ladder and draft.extra_levels < _MAX_EXTRA_LEVELS)
        self.remove_level_button.setEnabled(has_ladder and draft.extra_levels > 0)
        self.add_stat_button.setEnabled(editable and self.new_stat.count() > 0 and grid is not None)
        self.own_rows.setEnabled(has_ladder)

    def _price_changed(self, index: int, column: int) -> None:
        if self._syncing or self._grid is None or column != 1:
            return
        item = self.price_table.item(index, 1)
        key, _label, template = self._grid.price_items[index]
        draft = self._controller.draft
        try:
            value = int((item.text() if item is not None else "").strip())
        except ValueError:
            self._restore_cell(self.price_table, index, 1, draft.price_values.get(key, template))
            return
        draft.price_values[key] = value
        self._restyle_cell(self.price_table, index, 1, value, template)
        self._draft_changed(rebuild=False)
        self.price_state_changed.emit()

    def _refresh_status_choices(self) -> None:
        present = tuple(sorted(column.key for column in (self._grid.columns if self._grid else ()) if column.kind == STAT_KIND))
        cache_key = (id(self._controller.snapshot), present)
        if cache_key != self._status_choice_keys:
            self._status_choice_keys = cache_key
            current = self.new_stat.currentData()
            self.new_stat.blockSignals(True)
            try:
                self.new_stat.clear()
                for key, label, carried in self._controller.status_choices():
                    if key in present:
                        continue
                    self.new_stat.addItem(label if carried else f"{label} — experimental", key)
                index = self.new_stat.findData(current) if current is not None else -1
                self.new_stat.setCurrentIndex(max(0, index))
            finally:
                self.new_stat.blockSignals(False)
        self.add_stat_button.setEnabled(self.new_stat.count() > 0 and self._grid is not None)
        self._stat_choice_changed()

    def _stat_choice_changed(self, _index: int = 0) -> None:
        """Say what shipped equipment carries for this stat, and start the value there."""

        key = self.new_stat.currentData()
        self.stat_range_note.setToolTip("")
        if key is None:
            self.stat_range_note.set_note("", None)
            return
        measured = self._controller.status_value_range(int(key))
        label = self.new_stat.currentText().split(" — ")[0]
        if measured is None:
            self.stat_range_note.set_note(f"No shipped reference for {label}.", WARN)
            self.stat_range_note.setToolTip(f"No shipped equipment carries {label}, so there is no value to go by; whatever you type here is a guess.")
            return
        entries, low, middle, high = measured
        self.stat_range_note.set_note(
            f"Shipped range: {low:,}–{high:,}; median {middle:,}.",
            None,
        )
        self.stat_range_note.setToolTip(
            f"Shipped equipment carries {label} between {low:,} and {high:,} (median {middle:,}, {entries:,} entrie(s)). "
            "A value far outside that range has crashed the game when the item is bought."
        )
        if not self.new_stat_value.hasFocus():
            self.new_stat_value.setValue(int(middle))

    def _add_stat_column(self) -> None:
        """A new stat column after the template's stat columns, with the value on every
        level; the draft's cell values shift right past the insertion so nothing moves."""

        grid = self._grid
        key = self.new_stat.currentData()
        if grid is None or key is None:
            return
        key = int(key)
        draft = self._controller.draft
        if key in draft.extra_stat_keys or any(column.key == key and column.kind == STAT_KIND for column in grid.columns):
            return
        insert_at = sum(1 for column in grid.columns if column.kind == STAT_KIND)
        shifted = {}
        for (level, column_index), value in draft.grid_values.items():
            shifted[(level, column_index + 1 if column_index >= insert_at else column_index)] = value
        draft.grid_values = shifted
        draft.extra_stat_keys.append(key)
        rows = grid.level_count + draft.extra_levels
        for level in range(rows):
            draft.grid_values[(level, insert_at)] = int(self.new_stat_value.value())
        self._draft_changed(rebuild=True)

    def _removable_column_index(self) -> int:
        """The added stat column the Remove button drops: the selected one when the
        selection is on an added column, else the most recently added."""

        grid = self._grid
        if grid is None:
            return -1
        draft = self._controller.draft
        extra = set(draft.extra_stat_keys)
        current = self.table.currentColumn()
        if 0 <= current < len(grid.columns) and grid.columns[current].kind == STAT_KIND and grid.columns[current].key in extra:
            return current
        for key in reversed(draft.extra_stat_keys):
            index = next((i for i, column in enumerate(grid.columns) if column.kind == STAT_KIND and column.key == key), -1)
            if index >= 0:
                return index
        return -1

    def _remove_stat_column(self) -> None:
        grid = self._grid
        column_index = self._removable_column_index()
        if grid is None or column_index < 0:
            return
        draft = self._controller.draft
        draft.extra_stat_keys.remove(grid.columns[column_index].key)
        kept = {}
        for (level, index), value in draft.grid_values.items():
            if index == column_index:
                continue
            kept[(level, index - 1 if index > column_index else index)] = value
        draft.grid_values = kept
        self._draft_changed(rebuild=True)

    def _own_rows_changed(self, checked: bool) -> None:
        self._controller.draft.own_enhancement_rows = bool(checked)
        self._draft_changed(rebuild=False)

    def _refresh_stack(self) -> None:
        draft = self._controller.draft
        snapshot = self._controller.snapshot
        row = snapshot.rows.get(draft.template_key) if snapshot is not None else None
        extended = draft.inventory_settings.max_stack_count if draft.inventory_settings else None
        value = extended if extended is not None else draft.max_stack_count
        self.max_stack.setText('' if value is None else str(value))
        self.max_stack.setPlaceholderText(str(row.max_stack_count) if row else '')
        self.max_stack.setEnabled(row is not None)

    def _stack_changed(self) -> None:
        if self._syncing:
            return
        from dataclasses import replace
        from cdmw.domain.new_item.item_inventory import ItemInventorySettings
        from cdmw.ui.new_item.item_settings_editor import whole_number
        draft = self._controller.draft
        row = self._controller.snapshot.row(draft.template_key) if self._controller.snapshot is not None and draft.template_key is not None else None
        try:
            text = self.max_stack.text().strip()
            value = whole_number(text, 1, (1 << 64) - 1) if text else None
        except ValueError:
            self.rebuild()
            self.max_stack.setToolTip("Enter a whole number within the field's range.")
            return
        if row is not None and value == row.max_stack_count:
            value = None
        draft.max_stack_count = value if value is not None and value <= 0xffffffff else None
        settings = replace(draft.inventory_settings or ItemInventorySettings(),
                           max_stack_count=value if value is not None and value > 0xffffffff else None)
        draft.inventory_settings = None if settings == ItemInventorySettings() else settings
        self._draft_changed(rebuild=False)

    def _property_changed(self, name: str, value: float) -> None:
        if self._syncing or name not in self._template_properties:
            return
        value = int(value)
        inherited = self._template_properties[name][0]
        setattr(self._controller.draft, name, None if value == inherited else value)
        self._draft_changed(rebuild=False)

    def _one_copper(self) -> None:
        """Every shop price at every level and every base price becomes 1."""

        if self._grid is None or not self._stat_block_editable():
            return
        draft = self._controller.draft
        draft.include_perk_prices = False
        rows = self._grid.level_count + draft.extra_levels
        for column_index, column in enumerate(self._grid.columns):
            if column.kind == BUY_PRICE_KIND:
                for level in range(rows):
                    draft.grid_values[(level, column_index)] = 1
        for key, _label, _template in self._grid.price_items:
            draft.price_values[key] = 1
        draft.price_values[_COPPER_ITEM_KEY] = 1
        self._draft_changed(rebuild=True)
        self.price_state_changed.emit()

    def set_copper_price(self) -> bool:
        """Create or set the item's own Copper price, including from an empty price list."""

        if not self._stat_block_editable():
            return False
        self._one_copper()
        return True

    def _perk_prices_changed(self, checked: bool) -> None:
        if not self._syncing:
            self._controller.draft.include_perk_prices = bool(checked)
            self._draft_changed(rebuild=False)
            self.price_state_changed.emit()

    def _apply_scale(self) -> None:
        if self._grid is None:
            return
        self._controller.draft.grid_values.update(scaled_grid_values(self._grid, float(self.scale.value())))
        self._draft_changed(rebuild=True)

    def _column_values(self, column_index: int) -> list:
        draft, grid = self._controller.draft, self._grid
        rows = grid.level_count + draft.extra_levels
        values = []
        for level in range(rows):
            if (level, column_index) in draft.grid_values:
                values.append(draft.grid_values[(level, column_index)])
            else:
                values.append(self._template_value(level, column_index))
        return values

    def _apply_curve(self) -> None:
        if self._grid is None:
            return
        column_index = self._selected_stat_column_index()
        if column_index < 0:
            self._controller.status_message.emit("Select a stat column first; prices are not raw stats.", True)
            return
        try:
            curve = apply_curve(self._column_values(column_index), str(self.curve_mode.currentData()),
                                float(self.curve_factor.value()), minimum=-(1 << 31), maximum=(1 << 31) - 1)
        except ValueError as error:
            self._controller.status_message.emit(str(error), True)
            return
        draft = self._controller.draft
        for level, value in enumerate(curve):
            if value is not None:
                draft.grid_values[(level, column_index)] = int(value)
        self._draft_changed(rebuild=True)

    def _apply_flat(self) -> None:
        grid = self._grid
        if grid is None:
            return
        column_index = self._selected_stat_column_index()
        if column_index < 0:
            self._controller.status_message.emit("Select a stat column first; prices are not raw stats.", True)
            return
        draft = self._controller.draft
        rows = grid.level_count + draft.extra_levels
        for level in range(rows):
            draft.grid_values[(level, column_index)] = int(self.flat.value())
        self._draft_changed(rebuild=True)

    def _selected_stat_column_index(self) -> int:
        grid = self._grid
        if grid is None:
            return -1
        current = self.table.currentColumn()
        if 0 <= current < len(grid.columns) and grid.columns[current].kind == STAT_KIND:
            return current
        return next((index for index, column in enumerate(grid.columns) if column.kind == STAT_KIND), -1)

    def _add_level(self) -> None:
        """A new top level, seeded with the level below it so the plan actually creates it."""

        draft = self._controller.draft
        grid = self._grid
        if grid is None or draft.extra_levels >= _MAX_EXTRA_LEVELS or not grid.level_count:
            return
        new_level = grid.level_count + draft.extra_levels
        below = new_level - 1
        for column_index in range(len(grid.columns)):
            template = grid.template_values[below][column_index] if below < grid.level_count else grid.template_values[-1][column_index]
            value = draft.grid_values.get((below, column_index), template)
            if value is not None:
                draft.grid_values[(new_level, column_index)] = int(value)
        draft.extra_levels += 1
        self._draft_changed(rebuild=True)

    def _remove_level(self) -> None:
        """Drop the top added level and every value typed into it; template levels stay."""

        draft = self._controller.draft
        grid = self._grid
        if grid is None or draft.extra_levels <= 0:
            return
        top = grid.level_count + draft.extra_levels - 1
        for key in [key for key in draft.grid_values if key[0] == top]:
            del draft.grid_values[key]
        draft.extra_levels -= 1
        self._draft_changed(rebuild=True)

    def _reset(self) -> None:
        draft = self._controller.draft
        had_base_price_changes = bool(draft.price_values)
        draft.grid_values.clear()
        draft.price_values.clear()
        draft.include_perk_prices = True
        draft.extra_levels = 0
        draft.extra_stat_keys.clear()
        draft.max_stack_count = None
        draft.item_tier = None
        draft.required_level = None
        draft.max_durability = None
        draft.item_settings = self.item_settings.default_settings()
        draft.stat_settings = None
        draft.inventory_settings = None
        draft.definition_settings = None
        if draft.behavior_settings is not None and "prefabs" in draft.behavior_settings.fields:
            draft.behavior_settings = type(draft.behavior_settings)(
                fields={"prefabs": draft.behavior_settings.fields["prefabs"]}
            )
        else:
            draft.behavior_settings = None
        draft.own_enhancement_rows = False
        self.own_rows.blockSignals(True)
        self.own_rows.setChecked(False)
        self.own_rows.blockSignals(False)
        self._draft_changed(rebuild=True)
        if had_base_price_changes:
            self.price_state_changed.emit()

    def summary_text(self) -> tuple[str, bool]:
        return stats_summary(self._controller.draft, self._grid, translate=translate_active_ui_text)


__all__ = ["StatsPanel"]
