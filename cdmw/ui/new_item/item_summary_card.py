"""Step 4's docked Live Item Summary Card: what the item will carry, at a glance.

Read-only and synchronous: :meth:`StatsPanel.refresh_summary` builds an
:class:`~cdmw.domain.new_item.step4_rules.ItemSummary` from the draft (debounced) and
this card lays out its rows. Values are raw stored numbers, not in-game display values.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFormLayout, QFrame, QLabel, QVBoxLayout, QWidget

from cdmw.domain.new_item.step4_rules import ItemSummary, summary_lines
from cdmw.ui.new_item.ui_kit import EDIT, tinted


class ItemSummaryCard(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("new_item_summary_card")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setMinimumWidth(220)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        heading = QLabel("Live item summary")
        heading.setObjectName("SectionTitle")
        heading.setToolTip("Coloured values differ from the template.")
        layout.addWidget(heading)
        self.form = QFormLayout()
        self.form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        layout.addLayout(self.form)
        layout.addStretch(1)
        self.caveat = QLabel("Raw stored values; in-game balance is unverified.")
        self.caveat.setWordWrap(True)
        layout.addWidget(self.caveat)
        self.rows: tuple = ()
        self._changed: frozenset = frozenset()
        self.set_summary(ItemSummary())

    def set_summary(self, summary: ItemSummary) -> None:
        rows = summary_lines(summary)
        if (rows, summary.changed) == (self.rows, self._changed):
            return
        self.rows, self._changed = rows, summary.changed
        while self.form.rowCount():
            self.form.removeRow(0)
        for heading, value in rows:
            # What this item changes has the accent; what it takes from the template stays plain.
            label = QLabel(tinted(value, EDIT, bold=True) if heading in summary.changed else value)
            label.setWordWrap(True)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.form.addRow(f"{heading}:", label)

    def text(self) -> str:
        """The card as plain text, for tests and accessibility."""

        return "\n".join(f"{heading}: {value}" for heading, value in self.rows)


__all__ = ["ItemSummaryCard"]
