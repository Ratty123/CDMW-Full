"""Build Mod's **Body hiding (shrink tag)** settings for Morph & Refit outfits.

The shipped tags are read from the mounted game's ``partshrinkdesc.xml`` on a
worker thread. The default only changes the outfit's own prefabs; the
Advanced custom rule ships the shared descriptor and says so.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QGroupBox, QLabel, QListWidget, QVBoxLayout, QWidget,
)

from cdmw.domain.mesh.body_hiding import (
    BodyHidingChoice, ShrinkTagRule, approximate_cover_band, grouped_shrink_tags,
)
from cdmw.ui.mesh_editor.refit_background import RefitBackgroundRunner


class BodyHidingPanel(QGroupBox):
    def __init__(self, parent: QWidget | None = None, *, load_descriptor: Callable[[object], bytes] | None = None,
                 choice: BodyHidingChoice | None = None):
        super().__init__(parent)
        self.setObjectName("mesh_refit_body_hiding")
        self.setTitle(self.tr("Body hiding (shrink tag, experimental)"))
        self._rules: dict[str, ShrinkTagRule] = {}
        self._initial = choice
        self._runner = RefitBackgroundRunner()
        layout = QVBoxLayout(self)
        self.enabled_box = QCheckBox(self.tr("Use another shipped shrink tag for this outfit"), self)
        self.enabled_box.setObjectName("mesh_refit_body_hiding_enabled")
        if choice is not None and self.enabled_box.isEnabled():
            self.enabled_box.setChecked(True)
        layout.addWidget(self.enabled_box)
        hint = QLabel(self.tr(
            "Changes only this outfit's prefabs, so it never conflicts with another mod's shrink rules. "
            "The game decides what is hidden; the preview does not simulate it."), self)
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.tags = QComboBox(self)
        self.tags.setObjectName("mesh_refit_body_hiding_tag")
        self.tags.setModel(QStandardItemModel(self.tags))
        layout.addWidget(self.tags)
        self.readout = QLabel(self)
        self.readout.setObjectName("mesh_refit_body_hiding_readout")
        self.readout.setWordWrap(True)
        layout.addWidget(self.readout)
        self.custom = QCheckBox(self.tr("Custom rule (Advanced)"), self)
        self.custom.setObjectName("mesh_refit_body_hiding_custom")
        layout.addWidget(self.custom)
        self.remove_list = QListWidget(self)
        self.remove_list.setObjectName("mesh_refit_body_hiding_remove")
        self.remove_list.setMaximumHeight(100)
        self.add_list = QListWidget(self)
        self.add_list.setObjectName("mesh_refit_body_hiding_add")
        self.add_list.setMaximumHeight(100)
        self.remove_label = QLabel(self.tr("Stop hiding:"), self)
        self.add_label = QLabel(self.tr("Also hide:"), self)
        for widget in (self.remove_label, self.remove_list, self.add_label, self.add_list):
            layout.addWidget(widget)
        self.conflict = QLabel(self.tr(
            "Warning: A custom rule modifies a shared global game file (body-hiding rules). Any other mod that "
            "touches that file will overwrite this rule. Whenever possible, pick a built-in preset tag above "
            "instead so your mod stays isolated to this outfit."), self)
        self.conflict.setObjectName("mesh_refit_body_hiding_conflict")
        self.conflict.setWordWrap(True)
        layout.addWidget(self.conflict)
        self.status = QLabel(self)
        self.status.setObjectName("mesh_refit_body_hiding_status")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.enabled_box.toggled.connect(self._refresh)
        self.tags.currentIndexChanged.connect(self._tag_changed)
        self.custom.toggled.connect(self._refresh)
        self._refresh()
        if load_descriptor is not None:
            self.status.setText(self.tr("Reading the game's shrink tags..."))
            self._runner.start(lambda _log, stop: load_descriptor(stop), self.set_descriptor, self.status.setText)

    # -- catalogue -----------------------------------------------------------------------------

    def set_descriptor(self, data: bytes) -> None:
        from cdmw.core.equipment_visibility import shrink_rules

        try:
            rules = shrink_rules(data)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        self.set_rules(rules)

    def set_rules(self, rules) -> None:
        self._rules = {rule.name: rule for rule in rules}
        model = self.tags.model()
        model.clear()
        for group, members in grouped_shrink_tags(tuple(self._rules.values())):
            header = QStandardItem(self._group_labels().get(group, group))
            header.setFlags(Qt.ItemFlag.NoItemFlags)
            model.appendRow(header)
            for rule in members:
                item = QStandardItem("    " + rule.name)
                item.setData(rule.name, Qt.ItemDataRole.UserRole)
                model.appendRow(item)
        self.status.setText(self.tr("{count} shipped shrink tags.").format(count=len(self._rules)))
        initial = self._initial
        if initial is not None and initial.tag in self._rules:
            self.select_tag(initial.tag)
            self.custom.setChecked(initial.custom)
            self._fill_lists(initial)
        else:
            first = next((row for row in range(model.rowCount()) if model.item(row).data(Qt.ItemDataRole.UserRole)), -1)
            self.tags.setCurrentIndex(first)
        self._refresh()

    def _group_labels(self) -> dict[str, str]:
        return {"Head": self.tr("Head"), "Hair and face": self.tr("Hair and face"),
                "Upper body": self.tr("Upper body"), "Shoulders and cloak": self.tr("Shoulders and cloak"),
                "Hands": self.tr("Hands"), "Lower body": self.tr("Lower body"), "Feet": self.tr("Feet"),
                "Other": self.tr("Other")}

    def select_tag(self, tag: str) -> None:
        model = self.tags.model()
        for row in range(model.rowCount()):
            if model.item(row).data(Qt.ItemDataRole.UserRole) == tag:
                self.tags.setCurrentIndex(row)
                return
        raise ValueError(f"{tag} is not a shipped shrink tag.")

    def current_rule(self) -> ShrinkTagRule | None:
        tag = self.tags.currentData(Qt.ItemDataRole.UserRole)
        return self._rules.get(str(tag)) if tag else None

    def _fill_lists(self, choice: BodyHidingChoice | None = None) -> None:
        rule = self.current_rule()
        self.remove_list.clear()
        self.add_list.clear()
        if rule is None:
            return
        removed = set(choice.remove_receivers) if choice else set()
        added = set(choice.add_receivers) if choice else set()
        layers = sorted({name for other in self._rules.values() for name in other.receivers}
                        - set(rule.receivers), key=str.casefold)
        for widget, names, ticked in ((self.remove_list, rule.receivers, removed), (self.add_list, layers, added)):
            for name in names:
                widget.addItem(name)
                item = widget.item(widget.count() - 1)
                item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked if name in ticked else Qt.CheckState.Unchecked)

    def _tag_changed(self, *_args) -> None:
        self._fill_lists()
        self._refresh()

    def _refresh(self, *_args) -> None:
        on = self.enabled_box.isChecked() and bool(self._rules)
        custom = on and self.custom.isChecked()
        self.tags.setEnabled(on)
        self.custom.setEnabled(on)
        for widget in (self.remove_label, self.remove_list, self.add_label, self.add_list, self.conflict):
            widget.setVisible(custom)
        rule = self.current_rule()
        if rule is None:
            self.readout.clear()
            return
        band = approximate_cover_band(rule)
        text = self.tr("Hides: {layers}.").format(layers=", ".join(rule.receivers) or self.tr("nothing"))
        if band is not None:
            text += " " + self.tr("Skin covered (approximate): {low}% to {high}% of body height.").format(
                low=round(band[0] * 100), high=round(band[1] * 100))
        self.readout.setText(text)

    # -- result --------------------------------------------------------------------------------

    @staticmethod
    def _ticked(widget) -> tuple[str, ...]:
        return tuple(widget.item(row).text() for row in range(widget.count())
                     if widget.item(row).checkState() == Qt.CheckState.Checked)

    def choice(self) -> BodyHidingChoice | None:
        """The outfit's body hiding, or None when unchanged; raises ValueError when incomplete.

        Until the shipped tags have loaded, a stored choice (from a draft or an AI
        connection) stands as it is, so a quick Build never drops or erases it.
        """
        if not self.enabled_box.isChecked():
            return None
        if not self._rules:
            return self._initial
        rule = self.current_rule()
        if rule is None:
            raise ValueError("Choose a shipped shrink tag, or turn Body hiding off.")
        if not self.custom.isChecked():
            return BodyHidingChoice(rule.name)
        return BodyHidingChoice(rule.name, True, self._ticked(self.add_list), self._ticked(self.remove_list))

    def close_panel(self) -> None:
        self._runner.invalidate()


__all__ = ["BodyHidingPanel"]
