"""The small icons of the ordinary buttons, chosen by what the button does.

A button that adds, refreshes, exports, searches, deletes and so on has the same icon in every
tool, beside its name. The icon follows the button's first word, so no page picks its own. Buttons
whose word has no icon everybody knows stay plain text: an icon that has to be explained helps
nobody.

``cdmw.ui.display_scaling`` calls :func:`dress_button` for each button that is shown, and again
when its text changes (*Play* and *Pause*).
"""

from __future__ import annotations

from PySide6.QtCore import QSize
from PySide6.QtGui import QIcon, QPalette
from PySide6.QtWidgets import QAbstractButton, QApplication, QDialogButtonBox, QMessageBox, QPushButton, QToolButton

from cdmw.ui.shell.compact.icons import LineIconEngine

ICON_EXTENT = 14
#: Clear space to the right of the icon, before the button's text.
ICON_GAP = 3

#: The first word of a button's English text, without its dots, and its icon.
_ICON_OF_WORD = {
    "add": "plus",
    "new": "plus",
    "refresh": "refresh",
    "reload": "refresh",
    "rescan": "refresh",
    "scan": "refresh",
    "retry": "refresh",
    "export": "export",
    "build": "export",
    "import": "import",
    "save": "save",
    "open": "folder",
    "browse": "folder",
    "folder": "folder",
    "search": "search",
    "find": "search",
    "remove": "trash",
    "delete": "trash",
    "undo": "undo",
    "redo": "redo",
    "play": "play",
    "pause": "pause",
    "stop": "stop",
    "copy": "copy",
    "duplicate": "copy",
    "filters": "filter",
    "edit": "edit",
    "rename": "edit",
    "replace": "swap",
    "up": "up",
    "down": "down",
}
#: Buttons whose first word says something else than the word usually does.
_ICON_OF_TEXT = {
    "more filters": "filter",
    "preview settings": "settings",
    "build mod": "package",
}


class _ButtonIconEngine(LineIconEngine):
    """Drawn in the theme's quiet text colour, or in the colour of the main button's text.

    The palette is read when the icon is drawn, so a change of theme needs no new icons.
    """

    def __init__(self, name: str, on_accent: bool, extent: int = ICON_EXTENT) -> None:
        super().__init__(name, QApplication.palette(), extent)
        self.on_accent = on_accent

    def clone(self):
        return _ButtonIconEngine(self.name, self.on_accent, self.extent)

    def _ink(self, mode):
        palette = QApplication.palette()
        if mode == QIcon.Mode.Disabled:
            return palette.color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText)
        return palette.color(QPalette.ColorRole.BrightText if self.on_accent else QPalette.ColorRole.PlaceholderText)

    def state_key(self, mode, state) -> tuple:
        return ("button", self._ink(mode).rgba())

    def draw(self, painter, extent: float, mode, state) -> None:
        palette = QPalette(QApplication.palette())
        palette.setColor(QPalette.ColorRole.ButtonText, self._ink(mode))
        self.palette = palette
        super().draw(painter, extent, mode, state)


def icon_name_for(text: str) -> str:
    """The icon for a button with this English text, or an empty string."""

    plain = str(text or "").replace("&", "").replace("...", "").replace("\u2026", "").strip().lower()
    if plain in _ICON_OF_TEXT:
        return _ICON_OF_TEXT[plain]
    words = plain.split()
    return _ICON_OF_WORD.get(words[0], "") if words else ""


def button_icon(name: str, *, on_accent: bool = False) -> QIcon:
    return QIcon(_ButtonIconEngine(name, on_accent))


def icon_button(name: str, tip: str) -> QPushButton:
    """A small button without a name, for a step that every program draws the same way."""

    button = QPushButton()
    button.setIcon(button_icon(name))
    button.setProperty("iconOnly", True)
    button.setToolTip(tip)
    button.setAccessibleName(tip)
    return button


def quiet_icon(name: str, extent: int) -> QIcon:
    """A larger picture in the quiet text colour, for an empty panel."""

    return QIcon(_ButtonIconEngine(name, False, extent))


def _wants_icon(button: QAbstractButton) -> bool:
    if button.isCheckable() or button.property("plainText"):
        return False
    if isinstance(button, QToolButton):
        return button.property("commandButton") is True
    if not isinstance(button, QPushButton) or button.isFlat():
        return False
    return not isinstance(button.parentWidget(), (QDialogButtonBox, QMessageBox))


def dress_button(button: QAbstractButton) -> None:
    """Give ``button`` the icon of its word, unless its page gave it one."""

    worn = button.property("_wordIcon")
    if worn is None and not button.icon().isNull():
        return
    if not _wants_icon(button):
        return
    source = button.property("_i18n_source_text")
    name = icon_name_for(source if isinstance(source, str) and source else button.text())
    on_accent = (button.property("primaryAction") is True or button.property("newItemPrimary") is True
                 or button.objectName() == "EditorPrimaryButton")
    wanted = f"{name}{'!' if on_accent else ''}"
    if worn == wanted or (worn is None and not name):
        return
    button.setProperty("_wordIcon", wanted)
    button.setIcon(button_icon(name, on_accent=on_accent) if name else QIcon())
    button.setIconSize(QSize(ICON_EXTENT + ICON_GAP, ICON_EXTENT))


__all__ = ["ICON_EXTENT", "button_icon", "dress_button", "icon_button", "icon_name_for", "quiet_icon"]
