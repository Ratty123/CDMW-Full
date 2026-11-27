"""The Formula page: Filter (`where`) -> Formula -> live dry-run preview of one `.cdpatch` rule.

The widget only builds a rule document from its controls and shows a compiled preview; the
studio compiles on a worker, against the same table view an export uses. Targets list only
values the closed schema lets a recipe change (curated, or experimental when the studio's
toggle is on); keys, counts, variant tags and presence flags never appear.
"""

from __future__ import annotations

from typing import Mapping, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cdmw.domain.game_tables.cdpatch_compiler import CompiledRecipe
from cdmw.domain.game_tables.cdpatch_schema import PREDICATE_OPS, ROUNDING, SELECTOR_KINDS
from cdmw.services.active_ui_translation import translate_active_ui_text
from cdmw.services.game_table_edits import target_label

PREVIEW_ROWS = 50
MAX_CONDITIONS = 6
_OP_LABELS = {"eq": "equals", "ne": "is not", "gt": "greater than", "gte": "at least", "lt": "less than",
              "lte": "at most", "in": "is one of", "not_in": "is none of", "between": "between",
              "prefix": "starts with", "contains": "contains"}
_OPERATION_LABELS = {"multiply": "Multiply by", "add": "Add", "set": "Set to", "clamp": "Clamp between"}


def _number(text: str):
    text = str(text or "").strip().replace(",", "")
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return float(text)


def _label_for(target, owner: str = "") -> str:
    if isinstance(target, str):
        return f"{target_label(target)} ({target})"
    if target and isinstance(target[0], str) and not target[0].startswith("_"):
        return f"{target[0]} *: {target_label(target[-1])} ({target[-1]})"
    return "/".join(str(part) for part in target)


class _Condition(QWidget):
    removed = Signal(object)

    def __init__(self, fields, parent=None):
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.field = QComboBox()
        for label, target in fields:
            self.field.addItem(label, target)
        self.op = QComboBox()
        for op in PREDICATE_OPS:
            self.op.addItem(translate_active_ui_text(_OP_LABELS[op]), op)
        self.value = QLineEdit()
        self.value.setPlaceholderText(translate_active_ui_text("Value (a list: 1, 2, 3)"))
        remove = QPushButton("Remove")
        remove.clicked.connect(lambda _checked=False: self.removed.emit(self))
        row.addWidget(self.field, 2)
        row.addWidget(self.op, 1)
        row.addWidget(self.value, 1)
        row.addWidget(remove)

    def document(self) -> dict:
        op = str(self.op.currentData())
        target = self.field.currentData()
        text = self.value.text().strip()
        if op in ("in", "not_in"):
            items = [item.strip() for item in text.split(",") if item.strip()]
            parsed = [_number(item) if _looks_numeric(item) else item for item in items]
            value = parsed
        elif op == "between":
            low, _sep, high = text.partition("..") if ".." in text else text.partition(",")
            value = [_number(low), _number(high)]
        elif op in ("prefix", "contains") or target == "_stringKey":
            value = text
        else:
            value = _number(text)
        return {"field": list(target) if isinstance(target, tuple) else target, "op": op, "value": value}


#: The Rows choice lists a query first: most rules change many rows.
_SELECTOR_ORDER = tuple(sorted(SELECTOR_KINDS, key=lambda kind: kind != "query"))
_SELECTOR_LABELS = {"query": "Every row matching the conditions", "row": "The selected row only"}
_ROUNDING_LABELS = {"nearest": "Round to nearest", "floor": "Round down", "ceil": "Round up",
                    "none": "Do not round"}

def find_data(combo: QComboBox, value) -> int:
    """`combo.findData`, by equality: PySide compares tuple item data by identity."""

    for position in range(combo.count()):
        if combo.itemData(position) == value:
            return position
    return -1


def _looks_numeric(text: str) -> bool:
    try:
        float(text.replace(",", ""))
    except ValueError:
        return False
    return True


class QueryBuilder(QWidget):
    """Builds one rule; `preview_requested` and `add_requested` ask the studio to act."""

    preview_requested = Signal()
    add_requested = Signal()
    template_requested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._fields: list[tuple[str, object]] = []
        self._targets: list[tuple[str, object]] = []
        self.conditions: list[_Condition] = []
        layout = QVBoxLayout(self)
        intro = QLabel("Pick the rows, then the value to change and how. Preview shows what the rule would "
                       "change in the loaded table before you add it to the recipe.")
        intro.setObjectName("HintLabel")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        top = QHBoxLayout()
        top.addWidget(QLabel("Start from:"))
        self.template = QComboBox()
        self.template.setObjectName("gameTablesTemplateCombo")
        from cdmw.ui.game_tables.templates import STARTER_TEMPLATES, template_title

        self.template.addItem(translate_active_ui_text("Choose a starter template..."), "")
        for item in STARTER_TEMPLATES:
            self.template.addItem(template_title(item.key), item.key)
        self.template.activated.connect(self._template_chosen)
        top.addWidget(self.template, 1)
        layout.addLayout(top)

        grid = QGridLayout()
        grid.addWidget(QLabel("Rows:"), 0, 0)
        self.mode = QComboBox()
        self.mode.setObjectName("gameTablesSelectorMode")
        for kind in _SELECTOR_ORDER:
            self.mode.addItem(translate_active_ui_text(_SELECTOR_LABELS[kind]), kind)
        grid.addWidget(self.mode, 0, 1, 1, 3)
        layout.addLayout(grid)
        self.conditions_box = QVBoxLayout()
        layout.addLayout(self.conditions_box)
        self.add_condition_button = QPushButton("Add Condition")
        self.add_condition_button.clicked.connect(lambda _checked=False: self.add_condition())
        layout.addWidget(self.add_condition_button, 0, Qt.AlignmentFlag.AlignLeft)

        self.readonly_banner = QLabel(
            "This table has no directly editable fields yet (browse-only). Pick an editable table from the "
            "list, or enable 'Advanced: All Proven Fixed-Width Scalars (Experimental)' to inspect raw scalars."
        )
        self.readonly_banner.setObjectName("gameTablesFormulaReadOnly")
        self.readonly_banner.setWordWrap(True)
        self.readonly_banner.hide()
        layout.addWidget(self.readonly_banner)

        formula = QGridLayout()
        formula.addWidget(QLabel("Change:"), 0, 0)
        self.target = QComboBox()
        self.target.setObjectName("gameTablesTargetCombo")
        formula.addWidget(self.target, 0, 1, 1, 3)
        formula.addWidget(QLabel("How:"), 1, 0)
        self.operation = QComboBox()
        self.operation.setObjectName("gameTablesOperationCombo")
        for op in _OPERATION_LABELS:  # multiply first, the usual rule
            self.operation.addItem(translate_active_ui_text(_OPERATION_LABELS[op]), op)
        self.operation.currentIndexChanged.connect(self._update_operation_controls)
        formula.addWidget(self.operation, 1, 1)
        self.amount = QLineEdit("2")
        self.amount.setObjectName("gameTablesAmount")
        formula.addWidget(self.amount, 1, 2)
        self.rounding = QComboBox()
        for mode in ROUNDING:
            self.rounding.addItem(translate_active_ui_text(_ROUNDING_LABELS[mode]), mode)
        formula.addWidget(self.rounding, 1, 3)
        self.bounds_label = QLabel("Keep between:")
        formula.addWidget(self.bounds_label, 2, 0)
        self.minimum = QLineEdit()
        self.minimum.setPlaceholderText(translate_active_ui_text("lowest (optional)"))
        self.maximum = QLineEdit()
        self.maximum.setPlaceholderText(translate_active_ui_text("highest (optional)"))
        formula.addWidget(self.minimum, 2, 1)
        formula.addWidget(self.maximum, 2, 2)
        layout.addLayout(formula)
        self._update_operation_controls()

        buttons = QHBoxLayout()
        self.preview_button = QPushButton("Preview")
        self.preview_button.setObjectName("gameTablesPreview")
        self.preview_button.clicked.connect(lambda _checked=False: self.preview_requested.emit())
        self.add_button = QPushButton("Add to Recipe")
        self.add_button.setObjectName("gameTablesAddRule")
        self.add_button.setProperty("primaryAction", True)
        self.add_button.clicked.connect(lambda _checked=False: self.add_requested.emit())
        buttons.addWidget(self.preview_button)
        buttons.addWidget(self.add_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)

        self.summary = QLabel("")
        self.summary.setObjectName("gameTablesPreviewSummary")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.preview = QTableWidget(0, 6)
        self.preview.setObjectName("gameTablesPreviewTable")
        self.preview.setHorizontalHeaderLabels([translate_active_ui_text(text) for text in
                                                ("Row", "Name", "Value", "Before", "After", "Note")])
        self.preview.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.preview.verticalHeader().setVisible(False)
        layout.addWidget(self.preview, 1)
        self.set_enabled(False)

    # ----------------------------------------------------------------- table

    def _update_operation_controls(self) -> None:
        op = str(self.operation.currentData() or "multiply")
        needs_amount = op != "clamp"
        needs_round = op in ("multiply", "add")
        needs_bounds = op != "set"
        self.amount.setEnabled(needs_amount)
        self.rounding.setVisible(needs_round)
        self.bounds_label.setVisible(needs_bounds)
        self.minimum.setVisible(needs_bounds)
        self.maximum.setVisible(needs_bounds)
        placeholders = {
            "multiply": "Multiplier (e.g. 2)",
            "add": "Amount to add (e.g. 10)",
            "set": "Exact value to set",
            "clamp": "Use Keep between bounds below",
        }
        self.amount.setPlaceholderText(translate_active_ui_text(placeholders.get(op, "")))

    def load_field_for_edit(self, target, *, row_only: bool = True) -> bool:
        """Select `target` in the Formula builder so users can jump straight from Values."""

        position = find_data(self.target, target)
        if position < 0:
            return False
        if row_only:
            idx = self.mode.findData("row")
            if idx >= 0:
                self.mode.setCurrentIndex(idx)
        self.target.setCurrentIndex(position)
        set_idx = self.operation.findData("set")
        if set_idx >= 0 and not self.amount.text().strip():
            self.operation.setCurrentIndex(set_idx)
        self.clear_preview()
        return True

    def set_enabled(self, enabled: bool) -> None:
        for widget in (self.preview_button, self.add_button, self.add_condition_button, self.target, self.mode):
            widget.setEnabled(bool(enabled))

    def set_fields(self, fields, targets, *, has_loaded_table: bool = True) -> None:
        """`fields`: [(label, target)] a condition can read; `targets`: [(label, target)] a rule may change."""

        self._fields, self._targets = list(fields), list(targets)
        for condition in list(self.conditions):
            self.remove_condition(condition)
        self.target.clear()
        for label, target in self._targets:
            self.target.addItem(label, target)
        editable = bool(self._targets)
        self.set_enabled(editable)
        self.readonly_banner.setVisible(has_loaded_table and bool(fields) and not editable)
        self.clear_preview()

    def add_condition(self, document: Optional[Mapping] = None) -> Optional[_Condition]:
        if len(self.conditions) >= MAX_CONDITIONS or not self._fields:
            return None
        condition = _Condition(self._fields, self)
        condition.removed.connect(self.remove_condition)
        if document:
            target = document.get("field")
            target = tuple(target) if isinstance(target, list) else target
            position = find_data(condition.field, target)
            if position >= 0:
                condition.field.setCurrentIndex(position)
            condition.op.setCurrentIndex(max(0, condition.op.findData(document.get("op"))))
            value = document.get("value")
            condition.value.setText(", ".join(str(v) for v in value) if isinstance(value, list) else str(value))
        self.conditions.append(condition)
        self.conditions_box.addWidget(condition)
        return condition

    def remove_condition(self, condition) -> None:
        if condition in self.conditions:
            self.conditions.remove(condition)
            condition.setParent(None)
            condition.deleteLater()

    # ----------------------------------------------------------------- rule documents

    def rule_document(self, rule_id: str, table: str, *, row_key: Optional[int] = None,
                      string_key: str = "") -> dict:
        target = self.target.currentData()
        if target is None:
            raise ValueError(translate_active_ui_text("Load a table with values to change first."))
        op = str(self.operation.currentData())
        if self.mode.currentData() == "row":
            if row_key is None:
                raise ValueError(translate_active_ui_text("Select a row first."))
            selector = {"kind": "row", "key": int(row_key)}
            if string_key:
                selector["string_key"] = string_key
        else:
            selector = {"kind": "query", "where": [condition.document() for condition in self.conditions]}
        operation: dict = {"op": op}
        amount = _number(self.amount.text())
        if op == "set":
            operation["value"] = amount
        elif op == "multiply":
            operation["factor"] = amount
        elif op == "add":
            operation["amount"] = amount
        if op in ("multiply", "add") and self.rounding.currentData() != "nearest":
            operation["round"] = self.rounding.currentData()
        low, high = _number(self.minimum.text()), _number(self.maximum.text())
        if op != "set":
            if low is not None:
                operation["min"] = low
            if high is not None:
                operation["max"] = high
        return {"id": rule_id, "table": table, "layer": "active", "selector": selector,
                "target": list(target) if isinstance(target, tuple) else target, "operation": operation}

    def load_rule(self, rule: Mapping) -> None:
        """Fill the controls from a rule document (a starter template)."""

        selector = rule.get("selector", {})
        self.mode.setCurrentIndex(max(0, self.mode.findData(selector.get("kind", "query"))))
        for condition in list(self.conditions):
            self.remove_condition(condition)
        for predicate in selector.get("where", []):
            self.add_condition(predicate)
        target = rule.get("target")
        target = tuple(target) if isinstance(target, list) else target
        position = find_data(self.target, target)
        if position >= 0:
            self.target.setCurrentIndex(position)
        operation = rule.get("operation", {})
        self.operation.setCurrentIndex(max(0, self.operation.findData(operation.get("op"))))
        amount = operation.get("factor", operation.get("amount", operation.get("value", "")))
        self.amount.setText("" if amount is None else str(amount))
        self.rounding.setCurrentIndex(max(0, self.rounding.findData(operation.get("round", "nearest"))))
        self.minimum.setText("" if operation.get("min") is None else str(operation.get("min")))
        self.maximum.setText("" if operation.get("max") is None else str(operation.get("max")))

    def _template_chosen(self, _index: int) -> None:
        key = str(self.template.currentData() or "")
        if key:
            self.template_requested.emit(key)

    # ----------------------------------------------------------------- preview

    def clear_preview(self) -> None:
        self.summary.setText("")
        self.preview.setRowCount(0)

    def show_message(self, text: str) -> None:
        self.summary.setText(str(text))
        self.preview.setRowCount(0)

    def show_preview(self, compiled: CompiledRecipe, names: Mapping[int, str]) -> None:
        report = compiled.reports[0] if compiled.reports else None
        if report is None:
            self.show_message(translate_active_ui_text("Nothing to preview."))
            return
        if report.health == "incompatible":
            self.show_message(translate_active_ui_text("This rule cannot apply: {reason}").format(
                reason="; ".join(report.messages)))
            return
        skipped = ", ".join(f"{count:,} {reason.replace('_', ' ')}" for reason, count in report.skipped)
        self.summary.setText(translate_active_ui_text(
            "{rows:,} rows match; {changed:,} values change, {unchanged:,} stay the same, {clamped:,} are clamped"
            "{skipped}.").format(rows=report.matched_rows, changed=report.changed, unchanged=report.unchanged,
                                 clamped=report.clamped, skipped=f"; skipped: {skipped}" if skipped else ""))
        changes = compiled.changes[:PREVIEW_ROWS]
        self.preview.setUpdatesEnabled(False)
        try:
            self.preview.setRowCount(len(changes))
            clamp_brush = QBrush(QColor(214, 140, 40))
            for position, change in enumerate(changes):
                note = translate_active_ui_text("clamped") if change.clamped else ""
                cells = (str(change.key), str(names.get(change.key, change.string_key)),
                         _label_for(change.target, change.owner), _fmt(change.before), _fmt(change.after), note)
                for column, text in enumerate(cells):
                    item = QTableWidgetItem(text)
                    if change.clamped and column in (4, 5):
                        item.setForeground(clamp_brush)
                    self.preview.setItem(position, column, item)
        finally:
            self.preview.setUpdatesEnabled(True)


def _fmt(value) -> str:
    if isinstance(value, float):
        return f"{value:.6g}"
    return f"{value:,}" if isinstance(value, int) else str(value)


__all__ = ["PREVIEW_ROWS", "QueryBuilder"]
