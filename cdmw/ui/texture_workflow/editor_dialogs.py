from __future__ import annotations

"""Dialogs used by the standalone Textures UI."""

from typing import Dict, Optional

from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFormLayout, QLabel, QKeySequenceEdit, QVBoxLayout, QWidget

from cdmw.ui.display_scaling import scrollable_content

class ShortcutEditorDialog(QDialog):
    def __init__(
        self,
        *,
        shortcuts: Dict[str, str],
        labels: Dict[str, str],
        defaults: Dict[str, str],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Textures Shortcuts")
        self._defaults = defaults
        self._edits: Dict[str, QKeySequenceEdit] = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(6)

        hint = QLabel("Set the shortcuts you want for common Textures actions.")
        hint.setWordWrap(True)
        hint.setObjectName("HintLabel")
        layout.addWidget(hint)

        rows = QWidget()
        form = QFormLayout(rows)
        form.setContentsMargins(12, 12, 12, 12)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(6)
        for key, label in labels.items():
            edit = QKeySequenceEdit()
            edit.setMaximumSequenceLength(1)
            edit.setKeySequence(QKeySequence(shortcuts.get(key, defaults.get(key, ""))))
            self._edits[key] = edit
            form.addRow(label, edit)
        # There are more actions than a window has room for.
        scroll = scrollable_content(rows, self)
        scroll.setProperty("panel", True)
        layout.addWidget(scroll, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        defaults_button = buttons.addButton("Defaults", QDialogButtonBox.ResetRole)
        defaults_button.clicked.connect(self.reset_to_defaults)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.resize(460, 560)

    def reset_to_defaults(self) -> None:
        for key, edit in self._edits.items():
            edit.setKeySequence(QKeySequence(self._defaults.get(key, "")))

    def shortcut_map(self) -> Dict[str, str]:
        return {key: edit.keySequence().toString(QKeySequence.PortableText) for key, edit in self._edits.items()}


__all__ = ["ShortcutEditorDialog"]
