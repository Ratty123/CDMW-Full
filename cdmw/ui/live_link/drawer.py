"""The Live Link drawer: what Crimson Live Edit reports, and where to take it in CDMW.

Opened from the header chip or Window > Live Link.... It shows the game build Live Edit
runs, DMM's runtime mount, the active character, the item focused in Live Edit's editor and
the equipped gear, each with buttons that open it in a studio ("Pick from Game"), plus Setup.
It reads the hub's snapshot only; nothing here touches a file.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel, QMenu, QPushButton, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from cdmw.services.active_ui_translation import translate_active_ui_text
from cdmw.services.live_link_service import game_items
from cdmw.ui.live_link.hub import live_link_hub
from cdmw.ui.live_link.routing import TARGET_LABELS, TARGETS, open_item, report_status


class LiveLinkDrawer(QDialog):
    def __init__(self, shell, parent: QWidget | None = None, *, on_setup=None, on_refresh=None) -> None:
        super().__init__(parent)
        self.setObjectName("LiveLinkDrawer")
        self.setWindowTitle("Live Link")
        self.setModal(False)
        self.resize(640, 460)
        self._shell = shell
        self._items = ()
        layout = QVBoxLayout(self)
        self.state_label = QLabel()
        self.state_label.setObjectName("LiveLinkDrawerState")
        self.state_label.setWordWrap(True)
        layout.addWidget(self.state_label)
        facts = QFormLayout()
        self.build_value = QLabel()
        self.live_edit_value = QLabel()
        self.character_value = QLabel()
        self.dmm_value = QLabel()
        self.dmm_value.setWordWrap(True)
        for value in (self.build_value, self.live_edit_value, self.character_value, self.dmm_value):
            value.setTextInteractionFlags(Qt.TextSelectableByMouse)
        facts.addRow("Game build", self.build_value)
        facts.addRow("Crimson Live Edit", self.live_edit_value)
        facts.addRow("Character", self.character_value)
        facts.addRow("DMM at run time", self.dmm_value)
        layout.addLayout(facts)
        self.gear = QTreeWidget()
        self.gear.setObjectName("LiveLinkGearList")
        self.gear.setHeaderLabels(["Item", "Slot", "Key", "Archive path"])
        self.gear.setRootIsDecorated(False)
        self.gear.itemSelectionChanged.connect(self._selection_changed)
        layout.addWidget(self.gear, 1)
        jumps = QHBoxLayout()
        self.jump_buttons: dict[str, QPushButton] = {}
        for target in TARGETS:
            button = QPushButton(TARGET_LABELS[target].replace("&", "&&"))
            button.setObjectName(f"LiveLinkOpenIn_{target}")
            button.setToolTip(f"Open the selected item in {TARGET_LABELS[target]}.")
            button.clicked.connect(lambda _checked=False, chosen=target: self.open_selected(chosen))
            jumps.addWidget(button)
            self.jump_buttons[target] = button
        layout.addLayout(jumps)
        self.result_label = QLabel()
        self.result_label.setObjectName("HintLabel")
        self.result_label.setWordWrap(True)
        layout.addWidget(self.result_label)
        buttons = QDialogButtonBox()
        self.clear_button = buttons.addButton("Clear Live Preview", QDialogButtonBox.ActionRole)
        self.clear_button.setObjectName("LiveLinkClearPreview")
        self.clear_button.setToolTip("Put the item in the running game back as it was before CDMW's previews.")
        self.clear_button.clicked.connect(self.clear_preview)
        self.promote_button = QPushButton("Promote Live Edits")
        self.promote_button.setObjectName("LiveLinkPromote")
        self.promote_button.setToolTip("Bring Live Edit's live edits of the focused item into CDMW: a draft, Create New "
                                       "Item, or the last previewed mod as a CDMW mod. Live Edit's own export is unchanged.")
        promote_menu = QMenu(self.promote_button)
        for text, target in (("To a CDMW Draft", "draft"), ("Keep Last Preview as a Mod", "mod")):
            action = promote_menu.addAction(text)
            action.triggered.connect(lambda _checked=False, chosen=target: self.promote(chosen))
        promote_menu.addSeparator()
        # The studios read the record and apply it with their own controls.
        for text, target in (("Apply in Create New Item", "new_item"), ("Apply in Placement & Animations", "placement"),
                             ("Apply Move Speed in Speed & Prefabs", "speed"), ("Apply Materials in Mesh Editor", "mesh")):
            action = promote_menu.addAction(text.replace("&", "&&"))
            action.triggered.connect(lambda _checked=False, chosen=target: self.apply_record(chosen))
        promote_menu.addSeparator()
        open_action = promote_menu.addAction("Open Promoted Record...")
        open_action.triggered.connect(self.open_record)
        self.live_state_action = promote_menu.addAction("Use Live Edit's Current Edits Again")
        self.live_state_action.triggered.connect(self.use_live_state)
        self.live_state_action.setEnabled(False)
        self.promote_button.setMenu(promote_menu)
        buttons.addButton(self.promote_button, QDialogButtonBox.ActionRole)
        self.setup_button = buttons.addButton("Setup...", QDialogButtonBox.ActionRole)
        self.refresh_button = buttons.addButton("Check Again", QDialogButtonBox.ActionRole)
        buttons.addButton(QDialogButtonBox.Close)
        buttons.rejected.connect(self.close)
        if on_setup is not None:
            self.setup_button.clicked.connect(on_setup)
        if on_refresh is not None:
            self.refresh_button.clicked.connect(on_refresh)
        layout.addWidget(buttons)
        hub = live_link_hub()
        hub.snapshot_changed.connect(self.show_snapshot)
        self.show_snapshot(hub.snapshot)

    def show_snapshot(self, snapshot) -> None:
        self.state_label.setText(translate_active_ui_text(f"{snapshot.chip_text()}. {snapshot.message}"))
        status = snapshot.status or {}
        build = status.get("build", {})
        self.build_value.setText(build.get("exe", "") or "-")
        self.live_edit_value.setText(build.get("mod_version", "") or "-")
        self.character_value.setText(status.get("character", "") or "-")
        self.dmm_value.setText(translate_active_ui_text(str(snapshot.dmm.get("message", "")) or "-"))
        items = game_items(snapshot)
        if items != self._items:
            selected = self._selected_key()
            self._items = items
            self.gear.clear()
            for item in items:
                row = QTreeWidgetItem([("Focused: " if item.focused else "") + (item.name or item.label), item.slot,
                                       item.item_key, item.archive_path])
                self.gear.addTopLevelItem(row)
                if selected and (item.slot, item.item_key) == selected:
                    row.setSelected(True)
            if items and not self.gear.selectedItems():
                self.gear.topLevelItem(0).setSelected(True)
        self._selection_changed()

    def _selected_key(self):
        item = self.selected_item()
        return (item.slot, item.item_key) if item is not None else None

    def selected_item(self):
        rows = self.gear.selectedItems()
        if not rows:
            return None
        index = self.gear.indexOfTopLevelItem(rows[0])
        return self._items[index] if 0 <= index < len(self._items) else None

    def _selection_changed(self) -> None:
        snapshot = live_link_hub().snapshot
        enabled = self.selected_item() is not None and snapshot.connected
        for button in self.jump_buttons.values():
            button.setEnabled(enabled)
        self.clear_button.setEnabled(bool(snapshot.connected and "clear" in snapshot.ops))

    def apply_record(self, target: str) -> str:
        controller = live_link_hub().controller
        if controller is None:
            return "no controller"
        message = controller.apply_record(target, on_done=lambda text, _error: self.result_label.setText(
            translate_active_ui_text(text)))
        self.result_label.setText(translate_active_ui_text(message))
        return message

    def open_record(self, path: str | None = None) -> str:
        from PySide6.QtWidgets import QFileDialog

        controller = live_link_hub().controller
        if controller is None:
            return "no controller"
        if not path:
            root = controller.draft_root()
            path, _filter = QFileDialog.getOpenFileName(self, translate_active_ui_text("Open Promoted Record"),
                                                        str(root or ""), "live_link_promotion.json (*.json)")
            if not path:
                return ""
        message = controller.open_promoted_record(path)
        self._show_record_source(controller)
        self.result_label.setText(translate_active_ui_text(message))
        return message

    def use_live_state(self) -> str:
        controller = live_link_hub().controller
        if controller is None:
            return "no controller"
        controller.forget_promoted_record()
        self._show_record_source(controller)
        message = "Promote and Apply use Live Edit's current edits again."
        self.result_label.setText(translate_active_ui_text(message))
        return message

    def _show_record_source(self, controller) -> None:
        record = getattr(controller, "loaded_record", None)
        self.live_state_action.setEnabled(record is not None)
        self.promote_button.setText(translate_active_ui_text(
            f"Promote Live Edits (record: {record.label})" if record is not None else "Promote Live Edits"))

    def promote(self, target: str) -> str:
        controller = live_link_hub().controller
        if controller is None:
            return "no controller"
        self.result_label.setText(translate_active_ui_text("Promoting the live edits..."))
        return controller.promote(target, on_done=lambda message, _error: self.result_label.setText(
            translate_active_ui_text(message)))

    def clear_preview(self) -> int:
        from cdmw.ui.live_link.preview import previews

        lane = previews()
        if lane is None:
            return 0
        self.result_label.setText(translate_active_ui_text("Clearing the live preview..."))
        return lane.clear()

    def open_selected(self, target: str) -> tuple[bool, str]:
        item = self.selected_item()
        if item is None:
            return False, "Select an item first."
        opened, message = open_item(self._shell, target, item)
        self.result_label.setText(translate_active_ui_text(message))
        report_status(self._shell, message, error=not opened)
        return opened, message


__all__ = ["LiveLinkDrawer"]
