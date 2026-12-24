"""One highlighted button per page: the next step.

A page hands over the buttons that take turns being the next step; exactly one of them
carries the primary look, in the Qt pages (`primaryAction`) and in the ones the Rust
workspace draws (`newItemPrimary`).
"""

from __future__ import annotations

from typing import Iterable, Optional

from PySide6.QtWidgets import QAbstractButton


def highlight_next_step(buttons: Iterable[QAbstractButton], current: Optional[QAbstractButton]) -> None:
    """Give ``current`` the primary look and take it from the other ``buttons``."""

    for button in buttons:
        primary = button is current
        if bool(button.property("primaryAction")) is primary and bool(button.property("newItemPrimary")) is primary:
            continue
        button.setProperty("primaryAction", primary)
        button.setProperty("newItemPrimary", primary)
        style = button.style()
        style.unpolish(button)
        style.polish(button)
        button.update()


__all__ = ["highlight_next_step"]
