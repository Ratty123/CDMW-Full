"""One highlighted button per page or window: the next step.

A page hands over the buttons that take turns being the next step; exactly one of them
carries the primary look, in the Qt pages (`primaryAction`) and in the ones the Rust
workspace draws (`newItemPrimary`).

A window that opens on top gets its own main button by itself: ``cdmw.ui.window_look`` calls
:func:`mark_main_button` for each one that is shown.
"""

from __future__ import annotations

from typing import Iterable, Optional

from PySide6.QtWidgets import (
    QAbstractButton, QColorDialog, QDialog, QDialogButtonBox, QFileDialog, QFontDialog, QMessageBox, QPushButton,
)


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


def _is_main(button: QPushButton) -> bool:
    return button.property("primaryAction") is True or button.objectName() == "EditorPrimaryButton"


def _main_button(dialog: QDialog) -> Optional[QPushButton]:
    """What ``dialog`` is for: the one button that accepts or applies it, or the one its code made the default."""

    boxes = dialog.findChildren(QDialogButtonBox)
    for role in (QDialogButtonBox.AcceptRole, QDialogButtonBox.YesRole, QDialogButtonBox.ApplyRole):
        found = [button for box in boxes for button in box.buttons()
                 if box.buttonRole(button) == role and not button.isHidden()]
        if found:
            return found[0] if len(found) == 1 and isinstance(found[0], QPushButton) else None
    chosen = [button for button in dialog.findChildren(QPushButton) if button.isDefault() and not button.isHidden()]
    return chosen[0] if len(chosen) == 1 else None


def mark_main_button(dialog: QDialog) -> None:
    """Colour the main button of ``dialog`` when it opens, unless it has a coloured one already.

    A window where no button is recommended, such as a question about access, sets ``noMainButton``.
    """

    if isinstance(dialog, (QMessageBox, QFileDialog, QColorDialog, QFontDialog)) or dialog.property("noMainButton"):
        return
    if any(_is_main(button) for button in dialog.findChildren(QPushButton)):
        return
    main = _main_button(dialog)
    if main is not None:
        highlight_next_step([main], main)


__all__ = ["highlight_next_step", "mark_main_button"]
