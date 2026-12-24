"""Optional support dialog for the shell window."""

from __future__ import annotations

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import QApplication, QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from cdmw.constants import APP_KOFI_URL, APP_TITLE
from cdmw.ui.shell.compact.icons import compact_line_icon


class SupportDialogMixin:
    """Optional Ko-fi support dialog actions."""
    def _build_support_heart_icon(self) -> QIcon:
        return compact_line_icon("heart", QApplication.palette())

    def show_support_dialog(self, _checked: bool = False) -> None:
        dialog = QDialog(self)
        dialog.setObjectName("layout_cdmw_ui_shell_support_dialog_show_support_dialog_dialog")
        dialog.setWindowTitle(f"Support {APP_TITLE}")
        dialog.setMinimumWidth(440)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(12)
        message = QLabel(
            "This app has taken a lot of spare-time work to research, build, test, and keep improving. "
            "You absolutely do not need to tip. If the software helped you, saved time, or made modding a little easier, "
            "coffee money is appreciated and helps keep the project moving."
        )
        message.setWordWrap(True)
        message.setObjectName("HintLabel")
        layout.addWidget(message)
        button_row = QHBoxLayout()
        button_row.addStretch(1)
        support_button = QPushButton("Support Me")
        support_button.setIcon(self._build_support_heart_icon())
        support_button.setToolTip(APP_KOFI_URL)
        close_button = QPushButton("Close")
        button_row.addWidget(support_button)
        button_row.addWidget(close_button)
        layout.addLayout(button_row)

        support_button.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(APP_KOFI_URL)))
        close_button.clicked.connect(dialog.accept)
        dialog.exec()

__all__ = ["SupportDialogMixin"]
