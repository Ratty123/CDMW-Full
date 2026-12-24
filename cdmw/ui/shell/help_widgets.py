"""The small round "?" beside a control: its tooltip explains the control."""

from __future__ import annotations

from html import escape

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractButton, QToolButton

HELP_MARK_EXTENT = 18


def help_tooltip(text: str, *, width: int = 360) -> str:
    """``text`` as a tooltip that wraps at ``width``."""

    tooltip_html = escape(str(text)).replace("\n", "<br>")
    return f"<qt><div style='width: {width}px; white-space: normal;'>{tooltip_html}</div></qt>"


def as_help_mark(button: QAbstractButton) -> None:
    """Draw ``button`` as the mark. Its look is in the app's style sheet."""

    button.setText("?")
    button.setProperty("helpMark", True)
    button.setFixedSize(HELP_MARK_EXTENT, HELP_MARK_EXTENT)


def make_help_button(tooltip: str) -> QToolButton:
    button = QToolButton()
    button.setAutoRaise(True)
    button.setCursor(Qt.WhatsThisCursor)
    button.setToolTip(help_tooltip(tooltip))
    as_help_mark(button)
    return button


__all__ = ["HELP_MARK_EXTENT", "as_help_mark", "help_tooltip", "make_help_button"]
