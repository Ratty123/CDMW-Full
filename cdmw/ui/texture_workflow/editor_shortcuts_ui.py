from __future__ import annotations

"""Shortcut registration and editing UI for the standalone Texture Editor tab."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QDialog

from cdmw.ui.texture_workflow.editor_dialogs import ShortcutEditorDialog
from cdmw.ui.texture_workflow.editor_shortcuts import (
    default_texture_editor_shortcuts,
    texture_editor_shortcut_labels,
    texture_editor_shortcuts_updated_status_text,
)


class TextureEditorShortcutsUiMixin:
    def _register_shortcut(self, sequence_text: str, callback) -> None:
        text = (sequence_text or "").strip()
        if not text:
            return
        sequence = QKeySequence(text)
        normalized = sequence.toString(QKeySequence.SequenceFormat.PortableText) or text
        excluded = {
            QKeySequence(str(item)).toString(QKeySequence.SequenceFormat.PortableText) or str(item)
            for item in (getattr(self, "_excluded_shortcut_keys", ()) or ())
            if str(item or "").strip()
        }
        if normalized in excluded:
            return
        parent = getattr(self, "_shortcut_parent", None) or self
        shortcut = QShortcut(sequence, parent)
        shortcut.setContext(Qt.WidgetWithChildrenShortcut)
        shortcut.setEnabled(not self.workspace_embedded or self.job.mode == "edit")
        shortcut.activated.connect(callback)
        self._shortcut_objects.append(shortcut)

    def _rebuild_shortcuts(self) -> None:
        for shortcut in self._shortcut_objects:
            shortcut.setEnabled(False)
            shortcut.deleteLater()
        self._shortcut_objects = []
        # The app's one keymap (P12) holds the Texture Editor's keys by its own ids.
        from cdmw.services.keymap_store import texture_editor_bindings

        shortcut_map = texture_editor_bindings(self.settings)
        bindings = {
            "open_file": self.open_file_dialog,
            "open_archive": self.request_browse_archive,
            "open_compare": self.request_open_compare,
            "open_project": self.open_project_dialog,
            "save_project": self.save_project_dialog,
            "save_png": self.save_flattened_png_dialog,
            "send_replace": self.send_to_replace_assistant,
            "send_workflow": self.send_to_texture_workflow,
            "send_item_icons": self.send_to_item_icons,
            "undo": self.undo,
            "redo": self.redo,
            "clear_selection": self.clear_selection,
            "clear_selection_alt": self.clear_selection,
            "copy_selection_layer": self.copy_selection_to_new_layer,
            "new_layer": self.add_layer,
            "copy_layer": self.copy_content,
            "cut_selection": self.cut_selection_to_floating,
            "paste_layer": self.paste_content,
            "paste_centered": self.paste_content_centered,
            "transform_float_layer": self.float_active_layer_copy,
            "fit_view": lambda: self._set_fit_mode(True),
            "actual_size": lambda: self._set_zoom(1.0),
            "tool_paint": lambda: self._set_active_tool("paint"),
            "tool_erase": lambda: self._set_active_tool("erase"),
            "tool_fill": lambda: self._set_active_tool("fill"),
            "tool_gradient": lambda: self._set_active_tool("gradient"),
            "tool_smudge": lambda: self._set_active_tool("smudge"),
            "tool_dodge_burn": lambda: self._set_active_tool("dodge_burn"),
            "tool_move": lambda: self._set_active_tool("move"),
            "tool_rect": lambda: self._set_active_tool("select_rect"),
            "tool_lasso": lambda: self._set_active_tool("lasso"),
            "tool_clone": lambda: self._set_active_tool("clone"),
            "tool_heal": lambda: self._set_active_tool("heal"),
            "tool_patch": lambda: self._set_active_tool("patch"),
            "brush_smaller": lambda: self._nudge_brush_size(-1),
            "brush_larger": lambda: self._nudge_brush_size(1),
            "hardness_softer": lambda: self._nudge_brush_hardness(-1),
            "hardness_harder": lambda: self._nudge_brush_hardness(1),
            "toggle_quick_mask": self.toggle_quick_mask_shortcut,
        }
        excluded_actions = set(getattr(self, "_excluded_shortcut_actions", ()) or ())
        for key, callback in bindings.items():
            if key in excluded_actions:
                continue
            for sequence_text in shortcut_map.get(key, ()):
                self._register_shortcut(sequence_text, callback)
        # The editor's actions are registry commands (P12), embedded or not.
        from cdmw.ui.texture_workflow.editor_commands import install_texture_editor_commands

        install_texture_editor_commands(self, bindings, shortcut_map)

    def open_shortcuts_dialog(self) -> None:
        from cdmw.services.keymap_store import save_texture_editor_keys, texture_editor_keys
        from cdmw.ui.commands.registry import command_registry

        dialog = ShortcutEditorDialog(
            shortcuts=texture_editor_keys(self.settings),
            labels=texture_editor_shortcut_labels(),
            defaults=default_texture_editor_shortcuts(),
            parent=self,
        )
        if dialog.exec() != QDialog.Accepted:
            return
        save_texture_editor_keys(self.settings, dialog.shortcut_map())
        registry = command_registry()
        if registry is not None:
            registry.keymap_changed.emit()
        if not getattr(self, "_cdmw_follows_keymap", False) or registry is None:
            self._rebuild_shortcuts()
        self._set_status(texture_editor_shortcuts_updated_status_text(), False)


__all__ = ["TextureEditorShortcutsUiMixin"]
