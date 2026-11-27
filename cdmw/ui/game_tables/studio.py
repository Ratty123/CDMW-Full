"""Game Tables (Authoring): browse gameplay tables as related records and compose `.cdpatch` recipes.

The studio reads through `GameTableRelationService` on cancellable latest-wins lanes
(`cdmw.workers.game_table_workers`); constructing it does no I/O and the service is made
on first use. Every task captures its inputs before it starts and the studio accepts only
the newest result of each lane, so a slow table read never replaces a newer one. Writing a
recipe, an export or a DMM mod also runs on a lane; nothing writes to the game folder.

Pages: Values (every readable value, which ones a recipe may change, and links to the rows
they name), Used By, Base / DLC_01, Formula (a rule with a live dry-run preview) and Recipe
(the rules, `.cdpatch` files and the DMM mod). Back and Forward walk the rows visited.
"""

from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from cdmw.core.static_table_records import ALWAYS_LOCKED, DECODED_TABLES, editable_kinds
from cdmw.domain.game_tables.cdpatch_compiler import compile_recipe
from cdmw.domain.game_tables.cdpatch_schema import (
    FORMAT,
    CdpatchError,
    parse_recipe,
    recipe_document,
)
from cdmw.services.active_ui_translation import translate_active_ui_text
from cdmw.services.game_table_edits import TABLE_LABELS, table_label, target_label
from cdmw.services.game_table_relation_service import BADGE_OVERRIDE, badge
from cdmw.ui.game_tables.query_builder import QueryBuilder
from cdmw.ui.game_tables.rows_model import RowsModel
from cdmw.ui.game_tables.templates import template
from cdmw.workers.game_table_workers import GameTableLane

LANES = ("table", "names", "values", "detail", "used_by", "preview", "files")
#: The Values page lists at most this many values of one row (a quest row holds 57,604).
VALUES_LIMIT = 2000
EXPERIMENTAL_LABEL = "Advanced: All Proven Fixed-Width Scalars (Experimental)"


def _value_text(value) -> str:
    if isinstance(value, float):
        return f"{value:.6g}"
    return f"{value:,}" if isinstance(value, int) else str(value)


def _discover_builder_fields(loaded) -> tuple[list[tuple[str, object]], list[tuple[str, object]]]:
    fields: list[tuple[str, object]] = [
        (translate_active_ui_text("String key (_stringKey)"), "_stringKey"),
        (translate_active_ui_text("Row key (_key)"), "_key"),
    ]
    targets: list[tuple[str, object]] = []
    seen: set[object] = {"_key", "_stringKey"}
    for row in loaded.view.rows[:2000]:
        for value in row.values:
            if isinstance(value.target, str):
                key: object = value.target
                label = f"{target_label(key)} ({key})"
            else:
                key = (value.owner, "*", value.target[-1])
                label = f"{value.owner} *: {target_label(value.target[-1])} ({value.target[-1]})"
            if key in seen:
                continue
            seen.add(key)
            fields.append((label, key))
            if value.rule is not None and (not isinstance(key, str) or key not in ALWAYS_LOCKED):
                suffix = translate_active_ui_text(" (experimental, Set only)") if value.rule.experimental else ""
                targets.append((label + suffix, key))
    return fields, targets


class GameTablesStudio(QWidget):
    """The `game_tables` tool. Hosts may call `open_row(table, key)` to jump to a row."""

    row_shown = Signal(str, int)
    status_changed = Signal(str)

    def __init__(self, parent=None, *, service_factory: Optional[Callable[[], object]] = None,
                 synchronous: bool = False,
                 choose_save_path: Optional[Callable[[str, str], str]] = None,
                 choose_open_path: Optional[Callable[[str, str], str]] = None,
                 choose_dmm_folder: Optional[Callable[[], Optional[Path]]] = None,
                 confirm: Optional[Callable[[str], bool]] = None):
        super().__init__(parent)
        self.setObjectName("game_tables")
        self._service_factory = service_factory
        self._service = None
        self.choose_save_path = choose_save_path or self._ask_save_path
        self.choose_open_path = choose_open_path or self._ask_open_path
        self.choose_dmm_folder = choose_dmm_folder or self._ask_dmm_folder
        self.confirm = confirm or self._ask
        self._synchronous = bool(synchronous)
        self._editable_tables = editable_kinds()
        self.lanes = {name: GameTableLane(name, synchronous=synchronous, parent=self) for name in LANES}
        for name, lane in self.lanes.items():
            lane.completed.connect(lambda generation, result, n=name: self._lane_completed(n, generation, result))
            lane.failed.connect(lambda generation, message, n=name: self._lane_failed(n, generation, message))
            lane.busy_changed.connect(lambda _busy: self._update_controls())
        self.loaded = None
        self.names: dict[int, str] = {}
        self._key_sets: dict[str, frozenset] = {}
        self._pending_row: Optional[int] = None
        self._requests: dict[str, tuple] = {}
        self.history: list[tuple[str, int]] = []
        self.history_index = -1
        self._links: list = []
        self._value_targets: list = []
        self._used: tuple = ()
        self._template_after_load: Optional[dict] = None
        self.rules: list[dict] = []
        #: An opened recipe's own id, author, version, build, description and DMM appends.
        self._recipe_meta: dict = {}
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(150)
        self._filter_timer.timeout.connect(self._apply_filter)
        self._build()

    # ================================================================== layout

    def _populate_table_combo(self, *, editable_only: bool, preserve: str = "") -> None:
        current = preserve or str(self.table_combo.currentData() or "")
        self.table_combo.blockSignals(True)
        try:
            self.table_combo.clear()
            curated = sorted(TABLE_LABELS, key=lambda kind: table_label(kind).casefold())
            browse_suffix = translate_active_ui_text(" (browse only)")
            for kind in curated:
                if editable_only and kind not in self._editable_tables and kind != preserve:
                    continue
                label = translate_active_ui_text(table_label(kind))
                if kind not in self._editable_tables:
                    label += browse_suffix
                self.table_combo.addItem(label, kind)
            if not editable_only:
                for kind in sorted(DECODED_TABLES - set(curated)):
                    label = kind if kind in self._editable_tables else f"{kind}{browse_suffix}"
                    self.table_combo.addItem(label, kind)
            elif preserve and preserve in DECODED_TABLES and preserve not in self._editable_tables and preserve not in curated:
                self.table_combo.addItem(f"{preserve}{browse_suffix}", preserve)
            if current:
                pos = self.table_combo.findData(current)
                if pos >= 0:
                    self.table_combo.setCurrentIndex(pos)
        finally:
            self.table_combo.blockSignals(False)

    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        #: The relational browser, and pages other tools add (Speed tables, `add_page`).
        self.page_tabs = QTabWidget()
        self.page_tabs.setObjectName("gameTablesRootPages")
        self.page_tabs.setDocumentMode(True)
        self.page_tabs.tabBar().setVisible(False)  # one page: no tab bar
        self._page_keys: list[str] = ["tables"]
        main = QWidget()
        main.setObjectName("gameTablesMainPage")
        self.page_tabs.addTab(main, "Tables & recipes")
        outer.addWidget(self.page_tabs)
        layout = QVBoxLayout(main)
        intro = QLabel(
            "Step 1: Choose a table (loads automatically). Step 2: Inspect rows in Values/Links or "
            "build batch edits in Formula, then write a DMM mod from Recipe. Effect in game has not been verified."
        )
        intro.setObjectName("HintLabel")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        top = QHBoxLayout()
        top.addWidget(QLabel("Table:"))
        self.table_combo = QComboBox()
        self.table_combo.setObjectName("gameTablesTableCombo")
        self.table_combo.activated.connect(lambda _index: self.open_table(str(self.table_combo.currentData())))
        top.addWidget(self.table_combo, 2)
        self.editable_only_checkbox = QCheckBox("Editable tables only")
        self.editable_only_checkbox.setObjectName("gameTablesEditableOnly")
        self.editable_only_checkbox.setChecked(True)
        self.editable_only_checkbox.setToolTip(translate_active_ui_text(
            "Show only tables with curated editable fields. Uncheck to browse all decoded game tables."
        ))
        self.editable_only_checkbox.toggled.connect(
            lambda checked: self._populate_table_combo(editable_only=checked)
        )
        top.addWidget(self.editable_only_checkbox)
        self._populate_table_combo(editable_only=True)
        self.load_button = QPushButton("Reload")
        self.load_button.setObjectName("gameTablesLoad")
        self.load_button.clicked.connect(lambda _checked=False: self.open_table(str(self.table_combo.currentData())))
        top.addWidget(self.load_button)
        self.filter = QLineEdit()
        self.filter.setObjectName("gameTablesFilter")
        self.filter.setClearButtonEnabled(True)
        self.filter.setPlaceholderText(translate_active_ui_text("Filter rows by key, name or string key"))
        self.filter.textChanged.connect(self._filter_changed)
        self.filter.returnPressed.connect(self._apply_filter)
        top.addWidget(self.filter, 2)
        self.experimental = QCheckBox(EXPERIMENTAL_LABEL)
        self.experimental.setObjectName("gameTablesExperimental")
        self.experimental.setToolTip(translate_active_ui_text(
            "Offer every fixed-width value the closed schema proves, as Set-only experimental values. Keys, "
            "counts, indexes, types, variant tags and presence flags stay locked."))
        self.experimental.toggled.connect(self._experimental_toggled)
        top.addWidget(self.experimental)
        layout.addLayout(top)

        self.table_mode_label = QLabel("")
        self.table_mode_label.setObjectName("gameTablesModeBanner")
        self.table_mode_label.setWordWrap(True)
        self.table_mode_label.hide()
        layout.addWidget(self.table_mode_label)

        crumbs = QHBoxLayout()
        self.back_button = QToolButton()
        self.back_button.setObjectName("gameTablesBack")
        self.back_button.setText(translate_active_ui_text("Back"))
        self.back_button.clicked.connect(lambda _checked=False: self.back())
        self.forward_button = QToolButton()
        self.forward_button.setObjectName("gameTablesForward")
        self.forward_button.setText(translate_active_ui_text("Forward"))
        self.forward_button.clicked.connect(lambda _checked=False: self.forward())
        self.breadcrumbs = QLabel("")
        self.breadcrumbs.setObjectName("gameTablesBreadcrumbs")
        crumbs.addWidget(self.back_button)
        crumbs.addWidget(self.forward_button)
        crumbs.addWidget(self.breadcrumbs, 1)
        self.export_csv_button = QPushButton("Export CSV...")
        self.export_csv_button.clicked.connect(lambda _checked=False: self.export_rows("csv"))
        self.export_json_button = QPushButton("Export JSON...")
        self.export_json_button.clicked.connect(lambda _checked=False: self.export_rows("json"))
        crumbs.addWidget(self.export_csv_button)
        crumbs.addWidget(self.export_json_button)
        layout.addLayout(crumbs)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.rows_model = RowsModel(self)
        self.rows = QTableView()
        self.rows.setObjectName("gameTablesRows")
        self.rows.setModel(self.rows_model)
        self.rows.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.rows.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.rows.verticalHeader().setVisible(False)
        self.rows.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.rows.horizontalHeader().setStretchLastSection(True)
        self.rows.selectionModel().currentRowChanged.connect(lambda current, _previous: self._row_selected(current.row()))
        splitter.addWidget(self.rows)

        self._build_pages()
        splitter.addWidget(self.pages)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)
        layout.addWidget(splitter, 1)

        self.message = QLabel("Choose a table above to load its rows.")
        self.message.setObjectName("gameTablesMessage")
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self._update_controls()

    def _build_pages(self) -> None:
        """The Values, Used By, Base / DLC_01, Formula and Recipe pages."""

        self.pages = QTabWidget()
        self.pages.setObjectName("gameTablesPages")
        self.values = QTableWidget(0, 4)
        self.values.setObjectName("gameTablesValues")
        self.values.setHorizontalHeaderLabels([translate_active_ui_text(text) for text in
                                               ("Value", "Current", "Editing", "Link")])
        self.values.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.values.verticalHeader().setVisible(False)
        self.values.cellDoubleClicked.connect(lambda row, _column: self.follow_link(row))
        self.values.itemSelectionChanged.connect(self._update_controls)
        values_page = QWidget()
        values_layout = QVBoxLayout(values_page)
        values_layout.addWidget(self.values, 1)
        values_buttons = QHBoxLayout()
        self.follow_button = QPushButton("Open Linked Row")
        self.follow_button.setObjectName("gameTablesFollow")
        self.follow_button.clicked.connect(lambda _checked=False: self.follow_link(self.values.currentRow()))
        values_buttons.addWidget(self.follow_button)
        self.edit_in_formula_button = QPushButton("Edit in Formula →")
        self.edit_in_formula_button.setObjectName("gameTablesEditInFormula")
        self.edit_in_formula_button.clicked.connect(
            lambda _checked=False: self.edit_selected_in_formula(self.values.currentRow())
        )
        values_buttons.addWidget(self.edit_in_formula_button)
        values_buttons.addStretch(1)
        values_layout.addLayout(values_buttons)
        self.pages.addTab(values_page, translate_active_ui_text("Values"))

        used_page = QWidget()
        used_layout = QVBoxLayout(used_page)
        self.used_by_button = QPushButton("Find Where This Row Is Used")
        self.used_by_button.setObjectName("gameTablesUsedBy")
        self.used_by_button.clicked.connect(lambda _checked=False: self.find_used_by())
        used_layout.addWidget(self.used_by_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.used_by = QTableWidget(0, 4)
        self.used_by.setObjectName("gameTablesUsedByTable")
        self.used_by.setHorizontalHeaderLabels([translate_active_ui_text(text) for text in
                                                ("Table", "Row", "String key", "Through")])
        self.used_by.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.used_by.verticalHeader().setVisible(False)
        self.used_by.cellDoubleClicked.connect(lambda row, _column: self.open_used_by(row))
        used_layout.addWidget(self.used_by, 1)
        self.pages.addTab(used_page, translate_active_ui_text("Used By"))

        diff_page = QWidget()
        diff_layout = QVBoxLayout(diff_page)
        self.layer_badge = QLabel("")
        self.layer_badge.setObjectName("gameTablesLayerBadge")
        diff_layout.addWidget(self.layer_badge)
        self.diff = QTableWidget(0, 3)
        self.diff.setObjectName("gameTablesLayerDiff")
        self.diff.setHorizontalHeaderLabels([translate_active_ui_text(text) for text in ("Value", "Base", "DLC_01")])
        self.diff.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.diff.verticalHeader().setVisible(False)
        diff_layout.addWidget(self.diff, 1)
        self.pages.addTab(diff_page, translate_active_ui_text("Base / DLC_01"))

        self.builder = QueryBuilder()
        self.builder.preview_requested.connect(self.preview_rule)
        self.builder.add_requested.connect(self.add_rule)
        self.builder.template_requested.connect(self.apply_template)
        self.pages.addTab(self.builder, translate_active_ui_text("Formula"))

        recipe_page = QWidget()
        recipe_layout = QVBoxLayout(recipe_page)
        names_row = QHBoxLayout()
        names_row.addWidget(QLabel("Recipe:"))
        self.recipe_title = QLineEdit(translate_active_ui_text("Game table recipe"))
        self.recipe_title.setObjectName("gameTablesRecipeTitle")
        names_row.addWidget(self.recipe_title, 1)
        recipe_layout.addLayout(names_row)
        self.rule_list = QListWidget()
        self.rule_list.setObjectName("gameTablesRules")
        recipe_layout.addWidget(self.rule_list, 1)
        recipe_buttons = QHBoxLayout()
        self.remove_rule_button = QPushButton("Remove Rule")
        self.remove_rule_button.clicked.connect(lambda _checked=False: self.remove_rule(self.rule_list.currentRow()))
        self.clear_rules_button = QPushButton("Clear Rules")
        self.clear_rules_button.setObjectName("gameTablesClearRules")
        self.clear_rules_button.clicked.connect(lambda _checked=False: self.clear_rules())
        self.save_button = QPushButton("Save Recipe...")
        self.save_button.setObjectName("gameTablesSaveRecipe")
        self.save_button.clicked.connect(lambda _checked=False: self.save_recipe())
        self.open_button = QPushButton("Open Recipe...")
        self.open_button.clicked.connect(lambda _checked=False: self.open_recipe())
        self.export_button = QPushButton("Write DMM Mod…")
        self.export_button.setObjectName("gameTablesWriteMod")
        self.export_button.setProperty("primaryAction", True)
        self.export_button.clicked.connect(lambda _checked=False: self.write_mod())
        for button in (self.remove_rule_button, self.clear_rules_button, self.save_button, self.open_button, self.export_button):
            recipe_buttons.addWidget(button)
        recipe_buttons.addStretch(1)
        recipe_layout.addLayout(recipe_buttons)
        self._recipe_tab_index = self.pages.addTab(recipe_page, translate_active_ui_text("Recipe"))

    # ================================================================== service and lanes

    def add_page(self, key: str, title: str, widget: QWidget) -> None:
        """Add a page beside the table browser (the tab bar shows once there are two)."""

        self._page_keys.append(str(key))
        self.page_tabs.addTab(widget, title)
        self.page_tabs.tabBar().setVisible(self.page_tabs.count() > 1)

    def show_page(self, key: str) -> bool:
        if key not in self._page_keys:
            return False
        self.page_tabs.setCurrentIndex(self._page_keys.index(key))
        return True

    def current_page_key(self) -> str:
        return self._page_keys[self.page_tabs.currentIndex()]

    def service(self):
        if self._service is None:
            if self._service_factory is None:
                raise ValueError(translate_active_ui_text("Game Tables has no game to read."))
            self._service = self._service_factory()
        return self._service

    def _submit(self, lane: str, task, context=()) -> int:
        # Record the request first: a synchronous lane completes inside submit().
        expected = self.lanes[lane].generation + 1
        self._requests[lane] = (expected, *context)
        generation = self.lanes[lane].submit(task)
        if generation != expected:
            self._requests[lane] = (generation, *context)
        return generation

    def _context(self, lane: str, generation: int):
        request = self._requests.get(lane)
        if request is None or request[0] != generation or not self.lanes[lane].is_current(generation):
            return None
        return request[1:]

    def _lane_completed(self, lane: str, generation: int, result) -> None:
        context = self._context(lane, generation)
        if context is None:
            return
        getattr(self, f"_{lane}_done")(result, *context)

    def _lane_failed(self, lane: str, generation: int, message: str) -> None:
        if self._context(lane, generation) is None:
            return
        if lane == "table":
            self._pending_row = None
        self._show_studio_message(message)
        self._update_controls()

    def request_shutdown(self) -> None:
        for lane in self.lanes.values():
            lane.request_shutdown()

    def iter_shutdown_workers(self):
        workers = []
        for lane in self.lanes.values():
            workers.extend(lane.iter_shutdown_workers())
        return tuple(workers)

    def _show_studio_message(self, text: str) -> None:
        self.message.setText(str(text))
        self.status_changed.emit(str(text))

    # ================================================================== tables and rows

    def current_table(self) -> str:
        return self.loaded.table if self.loaded is not None else ""

    def current_row(self):
        if self.loaded is None:
            return None
        return self.rows_model.row_at(self.rows.currentIndex().row())

    def open_table(self, table: str, *, row: Optional[int] = None) -> None:
        if table not in DECODED_TABLES:
            self._show_studio_message(translate_active_ui_text("{table} has no closed record schema.").format(table=table))
            return
        try:
            service = self.service()
        except (ValueError, OSError) as exc:
            self._show_studio_message(str(exc))
            return
        experimental = self.experimental.isChecked()
        self._pending_row = row
        position = self.table_combo.findData(table)
        if position < 0:
            self._populate_table_combo(
                editable_only=self.editable_only_checkbox.isChecked(),
                preserve=table,
            )
            position = self.table_combo.findData(table)
        if position >= 0:
            self.table_combo.blockSignals(True)
            try:
                self.table_combo.setCurrentIndex(position)
            finally:
                self.table_combo.blockSignals(False)
        for lane in ("names", "values", "detail", "used_by", "preview"):
            self.lanes[lane].cancel()
        self._show_studio_message(translate_active_ui_text("Reading {table}...").format(table=table_label(table)))
        self.load_button.setEnabled(False)

        def task(_log, stop_event: threading.Event):
            loaded = service.load(table, experimental=experimental, stop_event=stop_event)
            fields, targets = _discover_builder_fields(loaded)
            return loaded, fields, targets

        self._submit("table", task, (table, experimental))

    def _table_done(self, result, table: str, _experimental: bool) -> None:
        loaded, fields, targets = result
        self.loaded = loaded
        self._key_sets[table] = frozenset(loaded.index)
        self.names = {}
        self.rows_model.set_rows(loaded.view.rows, filter_text=self.filter.text())
        refused = len(loaded.view.refused)
        self._show_studio_message(translate_active_ui_text("{table}: {rows:,} rows{refused}.").format(
            table=table_label(table), rows=len(loaded.view.rows),
            refused=translate_active_ui_text("; {count:,} could not be read").format(count=refused) if refused else ""))
        self.builder.set_fields(fields, targets, has_loaded_table=True)
        self._update_table_mode_banner(table, len(targets))
        rule, self._template_after_load = self._template_after_load, None
        if rule is not None and rule.get("table") == table:
            self.builder.load_rule(rule)
        self._request_names(loaded)
        pending, self._pending_row = self._pending_row, None
        if pending is not None:
            self._select_key(pending)
        elif self.rows_model.rowCount():
            self.rows.selectRow(0)
        self._update_controls()

    def _update_table_mode_banner(self, table: str, target_count: int) -> None:
        if table in self._editable_tables:
            text = translate_active_ui_text(
                "Editable table ({name}): inspect rows on Values, or compose batch rules on Formula -> Recipe."
            ).format(name=table_label(table))
        elif target_count > 0:
            text = translate_active_ui_text(
                "Experimental scalars enabled for {name}: fixed-width Set rules are available (untested in game)."
            ).format(name=table_label(table))
        else:
            text = translate_active_ui_text(
                "Browse-only table ({name}): view Values, Links, and Used By (no curated editable fields yet)."
            ).format(name=table_label(table))
        self.table_mode_label.setText(text)
        self.table_mode_label.show()

    def _request_names(self, loaded) -> None:
        service = self.service()

        def task(_log, stop_event):
            return service.display_names(loaded, stop_event=stop_event)

        self._submit("names", task, (loaded,))

    def _names_done(self, names, loaded) -> None:
        if loaded is not self.loaded:
            return
        self.names = dict(names)
        self.rows_model.set_names(self.names)
        self._update_breadcrumbs()

    def _filter_changed(self, _text: str) -> None:
        if self._synchronous:
            self._apply_filter()
            return
        self._filter_timer.start()

    def _apply_filter(self) -> None:
        self._filter_timer.stop()
        self.rows_model.set_filter(self.filter.text())
        self._update_controls()

    def _experimental_toggled(self, _checked: bool) -> None:
        if self.loaded is not None:
            row = self.current_row()
            self.open_table(self.loaded.table, row=row.key if row is not None else None)

    def _select_key(self, key: int) -> bool:
        position = self.rows_model.position_of(int(key))
        if position < 0 and self.filter.text():
            self.filter.clear()
            if not self._synchronous:
                self._apply_filter()
            position = self.rows_model.position_of(int(key))
        if position < 0:
            self._show_studio_message(translate_active_ui_text("{table} has no row {key}.").format(
                table=table_label(self.current_table()), key=key))
            return False
        self.rows.selectRow(position)
        self.rows.scrollTo(self.rows_model.index(position, 0))
        return True

    def _row_selected(self, position: int) -> None:
        row = self.rows_model.row_at(position)
        if row is None or self.loaded is None:
            self.values.setRowCount(0)
            self._links = []
            self._value_targets = []
            self._update_controls()
            return
        entry = (self.loaded.table, row.key)
        if not self.history or self.history[self.history_index] != entry:
            del self.history[self.history_index + 1:]
            self.history.append(entry)
            self.history_index = len(self.history) - 1
        self._fill_values(row)
        self._fill_layer(row)
        self.used_by.setRowCount(0)
        self._update_breadcrumbs()
        self._update_controls()
        self.row_shown.emit(self.loaded.table, row.key)

    def open_row(self, table: str, key: int) -> None:
        """Show `table` row `key`, reading the table first when it is not the loaded one."""

        if self.loaded is not None and self.loaded.table == table and self.loaded.experimental == \
                self.experimental.isChecked():
            self._select_key(int(key))
            return
        self.open_table(table, row=int(key))

    # ================================================================== values and links

    def _fill_values(self, row) -> None:
        service, loaded, key = self.service(), self.loaded, row.key
        key_sets = dict(self._key_sets)
        limit = VALUES_LIMIT

        def task(_log, _stop_event):
            references = {}
            for reference in service.references(loaded, key):
                references.setdefault(
                    reference.path if not isinstance(reference.path, list) else tuple(reference.path),
                    reference,
                )
            entries = []
            for value in row.values:
                entries.append((value, references.pop(value.target, None)))
            for reference in references.values():  # list elements: no ValueView of their own
                entries.append((None, reference))
            total = len(entries)
            capped = total > limit
            if capped:
                entries = entries[:limit]
            prepared = []
            links = []
            targets = []
            for value, reference in entries:
                editable_target = None
                if value is not None:
                    name = value.target if isinstance(value.target, str) else value.target[-1]
                    label = target_label(value.target, value.owner) if not isinstance(value.target, str) else \
                        f"{target_label(value.target)} ({value.target})"
                    current = _value_text(value.value)
                    if name in ALWAYS_LOCKED:
                        editing = translate_active_ui_text("Locked: row identity")
                    elif value.rule is None:
                        editing = translate_active_ui_text("Locked")
                    elif value.rule.experimental:
                        editing = translate_active_ui_text("Experimental: Set only")
                        editable_target = value.target if isinstance(value.target, str) else (value.owner, "*", value.target[-1])
                    else:
                        editing = translate_active_ui_text("Editable")
                        editable_target = value.target if isinstance(value.target, str) else (value.owner, "*", value.target[-1])
                    is_bold = value.rule is not None
                else:
                    label = "/".join(str(part) for part in reference.path)
                    current = _value_text(reference.value)
                    editing = translate_active_ui_text("Locked: reference list")
                    is_bold = False
                link = ""
                if reference is not None:
                    known = key_sets.get(reference.relation.target)
                    link = f"-> {table_label(reference.relation.target)} {reference.value:,}"
                    if known is not None and reference.value not in known:
                        link += translate_active_ui_text(" (not a row)")
                links.append(reference)
                targets.append(editable_target)
                prepared.append(((label, current, editing, link), is_bold))
            return prepared, links, targets, capped, total, limit

        self._submit("values", task, (loaded, key))

    def _values_done(self, result, loaded, key: int) -> None:
        if loaded is not self.loaded:
            return
        prepared, links, targets, capped, total, limit = result
        if capped:
            self._show_studio_message(translate_active_ui_text(
                "Showing the first {shown:,} of {total:,} values of this row. The Formula page reaches all of "
                "them.").format(shown=limit, total=total))
        self._links = links
        self._value_targets = targets
        bold = QFont(self.values.font())
        bold.setBold(True)
        self.values.setUpdatesEnabled(False)
        self.values.blockSignals(True)
        try:
            self.values.setRowCount(len(prepared))
            for position, (cells, is_bold) in enumerate(prepared):
                for column, text in enumerate(cells):
                    item = QTableWidgetItem(text)
                    if column == 2 and is_bold:
                        item.setFont(bold)
                    self.values.setItem(position, column, item)
        finally:
            self.values.blockSignals(False)
            self.values.setUpdatesEnabled(True)
        self._update_controls()

    def edit_selected_in_formula(self, position: int = -1) -> bool:
        """Jump from an editable field in Values straight into the Formula builder."""

        target = None
        if 0 <= position < len(self._value_targets):
            target = self._value_targets[position]
        if target is None:
            target = next((item for item in self._value_targets if item is not None), None)
        if target is None:
            return False
        if not self.builder.load_field_for_edit(target, row_only=True):
            return False
        self.pages.setCurrentWidget(self.builder)
        return True

    def follow_link(self, position: int) -> bool:
        """Open the row the value at `position` names; False when it names none."""

        reference = self._links[position] if 0 <= position < len(self._links) else None
        if reference is None:
            self._show_studio_message(translate_active_ui_text("This value does not name a row of another table."))
            return False
        known = self._key_sets.get(reference.relation.target)
        if known is not None and reference.value not in known:
            self._show_studio_message(translate_active_ui_text("{value:,} is not a row of {table}.").format(
                value=reference.value, table=table_label(reference.relation.target)))
            return False
        self.open_row(reference.relation.target, reference.value)
        return True

    # ================================================================== history

    def back(self) -> bool:
        if self.history_index <= 0:
            return False
        self.history_index -= 1
        self._go(self.history[self.history_index])
        return True

    def forward(self) -> bool:
        if self.history_index >= len(self.history) - 1:
            return False
        self.history_index += 1
        self._go(self.history[self.history_index])
        return True

    def _go(self, entry) -> None:
        table, key = entry
        self.open_row(table, key)
        self._update_controls()

    def _update_breadcrumbs(self) -> None:
        start = max(0, self.history_index - 3)
        parts = []
        for index in range(start, self.history_index + 1):
            if 0 <= index < len(self.history):
                table, key = self.history[index]
                name = self.names.get(key, "") if self.loaded is not None and table == self.loaded.table else ""
                parts.append(f"{table_label(table)} {key}" + (f" ({name})" if name else ""))
        self.breadcrumbs.setText("  >  ".join(parts))

    # ================================================================== used by and layers

    def find_used_by(self) -> None:
        row = self.current_row()
        if row is None:
            return
        service, table, key = self.service(), self.loaded.table, row.key
        self.used_by_button.setEnabled(False)
        self._show_studio_message(translate_active_ui_text("Finding the rows that refer to {table} {key}...").format(
            table=table_label(table), key=key))

        def task(log, stop_event):
            def progress(done, total, current):
                if current:
                    log(f"{done + 1}/{total} {current}")
            return service.used_by(table, key, stop_event=stop_event, progress=progress)

        self._submit("used_by", task, (table, key))

    def _used_by_done(self, found, table: str, key: int) -> None:
        self.used_by.setUpdatesEnabled(False)
        self.used_by.blockSignals(True)
        try:
            self.used_by.setRowCount(len(found))
            for position, item in enumerate(found):
                for column, text in enumerate((table_label(item.source), str(item.key), item.string_key, item.field)):
                    self.used_by.setItem(position, column, QTableWidgetItem(text))
        finally:
            self.used_by.blockSignals(False)
            self.used_by.setUpdatesEnabled(True)
        self._used = tuple(found)
        self._show_studio_message(translate_active_ui_text("{count:,} rows refer to {table} {key}.").format(
            count=len(found), table=table_label(table), key=key))
        self._update_controls()

    def open_used_by(self, position: int) -> bool:
        found = getattr(self, "_used", ())
        if not 0 <= position < len(found):
            return False
        self.open_row(found[position].source, found[position].key)
        return True

    def _fill_layer(self, row) -> None:
        self.layer_badge.setText(translate_active_ui_text(badge(row)))
        self.diff.setRowCount(0)
        if badge(row) != BADGE_OVERRIDE:
            return
        service, loaded, key = self.service(), self.loaded, row.key

        def task(_log, _stop_event):
            return service.layer_versions(loaded, key)

        self._submit("detail", task, (loaded, key))

    def _detail_done(self, versions, loaded, key: int) -> None:
        row = self.current_row()
        if loaded is not self.loaded or row is None or row.key != key:
            return
        base = next((v.values for v in versions if "." not in v.stem), {})
        dlc = next((v.values for v in versions if "." in v.stem), {})
        names = [name for name in dict.fromkeys((*base, *dlc)) if base.get(name) != dlc.get(name)]
        self.diff.setUpdatesEnabled(False)
        self.diff.blockSignals(True)
        try:
            self.diff.setRowCount(len(names))
            for position, name in enumerate(names):
                for column, text in enumerate((name, _value_text(base.get(name, "")), _value_text(dlc.get(name, "")))):
                    self.diff.setItem(position, column, QTableWidgetItem(text))
        finally:
            self.diff.blockSignals(False)
            self.diff.setUpdatesEnabled(True)
        self.layer_badge.setText(translate_active_ui_text("{badge}: {count:,} values differ from the base copy.").format(
            badge=translate_active_ui_text(BADGE_OVERRIDE), count=len(names)))

    # ================================================================== formula and recipe

    def _fill_builder(self) -> None:
        fields, targets = _discover_builder_fields(self.loaded)
        self.builder.set_fields(fields, targets, has_loaded_table=True)

    def recipe_id(self) -> str:
        """The opened recipe's id, else one made from the title (recipes merge by id)."""

        opened = self._recipe_meta.get("id")
        if opened:
            return str(opened)
        slug = re.sub(r"[^a-z0-9._-]+", "-", self.recipe_title.text().strip().casefold()).strip("-._")
        return (slug or "game-tables-recipe")[:64].rstrip("-._") or "game-tables-recipe"

    def _rule_recipe(self, rules) -> object:
        document = {"format": FORMAT, "id": self.recipe_id(), "title": self.recipe_title.text().strip(),
                    "rules": list(rules)}
        for name in ("author", "version", "authored_game_build", "description"):
            if self._recipe_meta.get(name):
                document[name] = self._recipe_meta[name]
        if self._recipe_meta.get("dmm_appends"):
            document["dmm_appends"] = list(self._recipe_meta["dmm_appends"])
        if self.experimental.isChecked() or self._recipe_meta.get("experimental_scalars"):
            document["experimental_scalars"] = True
        return parse_recipe(document, tables=DECODED_TABLES)

    def _builder_rule(self, rule_id: str) -> Optional[dict]:
        if self.loaded is None:
            self.builder.show_message(translate_active_ui_text("Load a table first."))
            return None
        row = self.current_row()
        try:
            return self.builder.rule_document(rule_id, self.loaded.table, row_key=row.key if row else None,
                                              string_key=row.string_key if row else "")
        except (ValueError, TypeError) as exc:
            self.builder.show_message(str(exc))
            return None

    def preview_rule(self) -> None:
        rule = self._builder_rule("preview")
        if rule is None:
            return
        try:
            recipe = self._rule_recipe([rule])
        except CdpatchError as exc:
            self.builder.show_message(str(exc))
            return
        views, names = {self.loaded.table: self.loaded.view}, dict(self.names)
        self.builder.show_message(translate_active_ui_text("Previewing..."))

        def task(_log, _stop_event):
            return compile_recipe(recipe, views)

        self._submit("preview", task, (names,))

    def _preview_done(self, compiled, names) -> None:
        self.builder.show_preview(compiled, names)

    def _next_rule_id(self) -> str:
        taken = {rule["id"] for rule in self.rules} | {item.get("id") for item in self._recipe_meta.get("dmm_appends", ())}
        number = len(self.rules) + 1
        while f"r{number}" in taken:
            number += 1
        return f"r{number}"

    def add_rule(self) -> bool:
        rule = self._builder_rule(self._next_rule_id())
        if rule is None:
            return False
        try:
            self._rule_recipe([*self.rules, rule])
        except CdpatchError as exc:
            self.builder.show_message(str(exc))
            return False
        self.rules.append(rule)
        self._refresh_rules()
        self.builder.show_message(translate_active_ui_text("Added rule {rule} to the recipe.").format(rule=rule["id"]))
        return True

    def remove_rule(self, position: int) -> None:
        if 0 <= position < len(self.rules):
            del self.rules[position]  # the other rules keep their ids
            self._refresh_rules()

    def clear_rules(self) -> None:
        if self.rules:
            self.rules.clear()
            self._refresh_rules()

    def _refresh_rules(self) -> None:
        self.rule_list.clear()
        for rule in self.rules:
            target = rule["target"] if isinstance(rule["target"], str) else "/".join(map(str, rule["target"]))
            selector = rule["selector"]
            rows = (translate_active_ui_text("row {key}").format(key=selector["key"]) if selector["kind"] == "row"
                    else translate_active_ui_text("{count} condition(s)").format(count=len(selector["where"])))
            self.rule_list.addItem(f"{rule['id']}: {table_label(rule['table'])} {target}, {rows}, "
                                   f"{rule['operation']['op']}")
        count = len(self.rules)
        base_label = translate_active_ui_text("Recipe")
        self.pages.setTabText(self._recipe_tab_index, f"{base_label} ({count})" if count else base_label)
        self._update_controls()

    def apply_template(self, key: str) -> None:
        item = template(key)
        rule = item.clone("template")
        if self.loaded is None or self.loaded.table != item.table:
            self._template_after_load = rule
            self.open_table(item.table)
            return
        self.builder.load_rule(rule)

    def recipe(self):
        return self._rule_recipe(self.rules)

    # ================================================================== files and the DMM mod

    def save_recipe(self) -> None:
        try:
            recipe = self.recipe()
        except CdpatchError as exc:
            self._show_studio_message(str(exc))
            return
        path = self.choose_save_path(translate_active_ui_text("Save Recipe"), translate_active_ui_text("Game table recipe (*.cdpatch)"))
        if not path:
            return

        def task(_log, _stop_event):
            from cdmw.services.cdpatch_service import write_recipe

            return write_recipe(path, recipe)

        self._submit("files", task, ("saved",))

    def open_recipe(self) -> None:
        path = self.choose_open_path(translate_active_ui_text("Open Recipe"), translate_active_ui_text("Game table recipe (*.cdpatch)"))
        if not path:
            return

        def task(_log, _stop_event):
            from cdmw.services.cdpatch_service import read_recipe

            return read_recipe(path)

        self._submit("files", task, ("opened",))

    def export_rows(self, fmt: str) -> None:
        if self.loaded is None:
            return
        label = "CSV (*.csv)" if fmt == "csv" else "JSON (*.json)"
        path = self.choose_save_path(translate_active_ui_text("Export Rows"), label)
        if not path:
            return
        service, loaded, rows, names = self.service(), self.loaded, self.rows_model.visible_rows(), dict(self.names)

        def task(_log, _stop_event):
            from cdmw.services.game_table_relation_service import write_export

            return write_export(path, service.export_text(loaded, rows, names, fmt))

        self._submit("files", task, ("exported",))

    def write_mod(self) -> None:
        try:
            recipe = self.recipe()
        except CdpatchError as exc:
            self._show_studio_message(str(exc))
            return
        if not recipe.rules:
            self._show_studio_message(translate_active_ui_text("Add a rule to the recipe first."))
            return
        title = self.recipe_title.text().strip()
        if not title:
            self._show_studio_message(translate_active_ui_text("Name the recipe before writing its mod."))
            return
        folder = self.choose_dmm_folder()
        if folder is None:
            return
        from cdmw.services.game_table_edits import TableEditError, mod_destination

        try:
            _target, replaces = mod_destination(Path(folder), title)
        except TableEditError as exc:
            self._show_studio_message(str(exc))
            return
        question = (translate_active_ui_text("Replace the mod {title} that CDMW wrote earlier with these {count} "
                                             "rule(s)? The game archives are only read.")
                    if replaces else
                    translate_active_ui_text("Write {count} rule(s) as the DMM mod {title}? The game archives are "
                                             "only read."))
        if not self.confirm(question.format(count=len(recipe.rules), title=title)):
            return
        service = self.service()

        def task(log, stop_event):
            from cdmw.services.cdpatch_service import export_dmm_mod

            layers = {table: list(service.load(table, experimental=recipe.experimental_scalars,
                                               stop_event=stop_event).layers) for table in sorted(recipe.tables())}
            return export_dmm_mod([recipe], layers, parent=Path(folder), title=title,
                                  game_root=getattr(service, "game_root", None), on_log=log, stop_event=stop_event)

        self._submit("files", task, ("mod",))

    def _files_done(self, result, what: str) -> None:
        if what == "opened":
            document = recipe_document(result)
            self.rules = [dict(rule) for rule in document["rules"]]
            self._recipe_meta = {name: document[name] for name in
                                 ("id", "author", "version", "authored_game_build", "description",
                                  "experimental_scalars", "dmm_appends") if document.get(name)}
            self.recipe_title.setText(result.title or result.id)
            self.experimental.setChecked(bool(result.experimental_scalars) or self.experimental.isChecked())
            self._refresh_rules()
            self._show_studio_message(translate_active_ui_text("Opened a recipe with {count} rule(s).").format(
                count=len(self.rules)))
        elif what == "mod":
            folder = getattr(getattr(result, "result", None), "folder", "")
            self._show_studio_message(translate_active_ui_text(
                "Wrote the DMM mod into {folder}. Enable it in DMM and click Mount.").format(folder=folder))
        else:
            self._show_studio_message(translate_active_ui_text("Wrote {path}.").format(path=result))

    # ================================================================== chooser defaults (never in tests)

    def _ask_save_path(self, title: str, pattern: str) -> str:
        return QFileDialog.getSaveFileName(self, title, "", pattern)[0]

    def _ask_open_path(self, title: str, pattern: str) -> str:
        return QFileDialog.getOpenFileName(self, title, "", pattern)[0]

    def _ask_dmm_folder(self):
        from cdmw.ui.new_item.dmm_send_ui import choose_dmm_mods_folder

        return choose_dmm_mods_folder(self)

    def _ask(self, text: str) -> bool:
        return QMessageBox.question(self, translate_active_ui_text("Game Tables"), text) == \
            QMessageBox.StandardButton.Yes

    # ================================================================== controls

    def _update_controls(self) -> None:
        loaded = self.loaded is not None
        row = self.current_row() if loaded else None
        self.load_button.setEnabled(not self.lanes["table"].busy)
        self.back_button.setEnabled(self.history_index > 0)
        self.forward_button.setEnabled(0 <= self.history_index < len(self.history) - 1)
        self.used_by_button.setEnabled(row is not None and not self.lanes["used_by"].busy)
        self.export_csv_button.setEnabled(loaded)
        self.export_json_button.setEnabled(loaded)
        self.follow_button.setEnabled(any(link is not None for link in self._links))
        selected_val = self.values.currentRow()
        if 0 <= selected_val < len(self._value_targets):
            can_formula = self._value_targets[selected_val] is not None
        else:
            can_formula = any(target is not None for target in self._value_targets)
        self.edit_in_formula_button.setEnabled(can_formula)
        has_rules = bool(self.rules)
        self.save_button.setEnabled(has_rules)
        self.export_button.setEnabled(has_rules)
        self.remove_rule_button.setEnabled(has_rules)
        self.clear_rules_button.setEnabled(has_rules)



__all__ = ["EXPERIMENTAL_LABEL", "GameTablesStudio"]
