"""The Browse Archives file menu keeps most actions in submenus; tests find them by text."""

from __future__ import annotations


def menu_actions(menu) -> dict:
    """Every action of ``menu`` and its submenus by text, a submenu's own title left out."""

    found = {}
    # PySide on Windows deletes a submenu, with its actions, once Python lets go of the
    # submenu or of the action that opens it: the menu that was asked for holds on to both.
    menu.submenus_in_use = held = []
    for action in menu.actions():
        submenu = action.menu()
        if submenu is not None:
            held.extend((action, submenu))
            found.update(menu_actions(submenu))
        elif not action.isSeparator():
            found[action.text()] = action
    return found


def choose_export(monkeypatch, export_format: str, *, selected: bool = False, neutral: bool = False) -> list:
    """Answer the Export Model window; the opened windows are returned."""

    from PySide6.QtWidgets import QDialog

    from cdmw.ui.archive_browser.model_export_dialog import ModelExportDialog

    opened = []

    def answer(dialog):
        opened.append(dialog)
        (dialog.all_radio if selected else dialog.one_radio).setChecked(True)
        dialog.format_radios[export_format].setChecked(True)
        dialog.neutral_checkbox.setChecked(neutral)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(ModelExportDialog, "exec", answer)
    return opened
