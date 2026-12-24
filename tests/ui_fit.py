"""Measures whether everything a window shows fits: no text cut off, one height for all controls.

``test_every_tab_fits.py`` runs it over every tab, and ``test_unified_style.py`` over sample
controls and windows.
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractSpinBox,
    QCheckBox,
    QComboBox,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QRadioButton,
    QStyle,
    QStyleOptionButton,
    QStyleOptionComboBox,
    QTabBar,
    QToolButton,
    QWidget,
)


def visible_part(widget: QWidget) -> QRect:
    return widget.visibleRegion().boundingRect()


def _shown(root: QWidget, kinds: tuple[type, ...]) -> list[QWidget]:
    return [widget for widget in root.findChildren(QWidget)
            if isinstance(widget, kinds) and widget.isVisible() and not widget.visibleRegion().isEmpty()]


def _name(widget: QWidget) -> str:
    place = widget.mapTo(widget.window(), QPoint(0, 0))
    owner = widget.objectName() or type(widget).__name__
    return f"{owner} at {place.x()},{place.y()}"


def _label_problem(label: QLabel) -> str:
    text = label.text()
    if not text.strip() or "<" in text or not label.pixmap().isNull():
        return ""
    if type(label).text is not QLabel.text or type(label).paintEvent is not QLabel.paintEvent:
        return ""  # Shortens its text itself, with the whole text in its tooltip.
    room = label.contentsRect()
    if label.wordWrap():
        need = label.heightForWidth(label.width())
        return f"needs {need} px of height, has {label.height()}" if need > label.height() + 2 else ""
    need = max(label.fontMetrics().horizontalAdvance(line) for line in text.split("\n"))
    return f"needs {need} px, has {room.width()}" if need > room.width() + 1 else ""


def _button_problem(button: QAbstractButton) -> str:
    text = button.text().replace("&&", "\0").replace("&", "").replace("\0", "&").split("\n")[0]
    if not text:
        return ""
    if isinstance(button, QToolButton) and not button.toolButtonStyle().name.startswith("ToolButtonText"):
        return ""
    need = button.fontMetrics().horizontalAdvance(text)
    if isinstance(button, (QCheckBox, QRadioButton)):
        option = QStyleOptionButton()
        option.initFrom(button)
        element = QStyle.SubElement.SE_CheckBoxContents if isinstance(button, QCheckBox) else \
            QStyle.SubElement.SE_RadioButtonContents
        room = button.style().subElementRect(element, option, button).width()
    else:
        icon = button.iconSize().width() + 4 if not button.icon().isNull() else 0
        room = button.contentsRect().width() - icon - 4
    return f"needs {need} px, has {room}" if need > room + 1 else ""


def _combo_problem(combo: QComboBox) -> str:
    text = combo.currentText()
    if not text or combo.isEditable():
        return ""
    if combo.sizeAdjustPolicy() == QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon:
        return ""  # Says itself that its names can be too long for it; they end in an ellipsis.
    option = QStyleOptionComboBox()
    combo.initStyleOption(option)
    room = combo.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, option,
                                        QStyle.SubControl.SC_ComboBoxEditField, combo).width()
    need = combo.fontMetrics().horizontalAdvance(text)
    return f"needs {need} px, has {room}" if need > room + 2 else ""


def _outside_its_box(widget: QWidget) -> bool:
    """Whether the part that holds ``widget`` is too small for it. A scroll area's content is never cut this way."""

    box = widget.parentWidget()
    if box is None or box.layout() is None:
        return False
    return not box.rect().adjusted(-1, -1, 1, 1).contains(widget.geometry())


def cut_texts(root: QWidget) -> list[str]:
    """Every text in ``root`` that does not fit in its label, button or drop-down."""

    found = []
    for widget in _shown(root, (QLabel, QAbstractButton, QComboBox)):
        problem = (_label_problem(widget) if isinstance(widget, QLabel)
                   else _combo_problem(widget) if isinstance(widget, QComboBox) else _button_problem(widget))
        text = widget.currentText() if isinstance(widget, QComboBox) else widget.text()
        if problem:
            found.append(f"{text.splitlines()[0][:60]!r} ({_name(widget)}) {problem}")
        elif _outside_its_box(widget):
            found.append(f"{text.splitlines()[0][:60] if text else ''!r} ({_name(widget)}) is cut by its box")
        elif visible_part(widget).width() < widget.width() - 2:
            found.append(f"{text.splitlines()[0][:60] if text else ''!r} ({_name(widget)}) is partly hidden")
    return found


def controls(root: QWidget) -> list[QWidget]:
    """The buttons, fields, drop-downs and number boxes that stand in rows."""

    return [widget for widget in _shown(root, (QPushButton, QToolButton, QLineEdit, QComboBox, QAbstractSpinBox))
            if not isinstance(widget.parent(), (QAbstractSpinBox, QComboBox, QLineEdit))
            and not widget.property("helpMark") and not widget.property("taskRow")]


def uneven_controls(root: QWidget, height: int = 24) -> list[str]:
    """Every control in ``root`` that is not ``height`` pixels high."""

    return [f"{type(widget).__name__} {_name(widget)} is {widget.height()} px high"
            for widget in controls(root) if widget.height() != height]


def overlapping_controls(root: QWidget) -> list[str]:
    """Controls of one row or form that lie over each other."""

    rows: dict[int, list[QWidget]] = {}
    for widget in _shown(root, (QLabel, QAbstractButton, QLineEdit, QComboBox, QAbstractSpinBox)):
        owner = widget.parentWidget()
        if owner is not None and owner.layout() is not None and not isinstance(
                owner, (QAbstractSpinBox, QComboBox, QLineEdit, QAbstractButton)):
            rows.setdefault(id(owner), []).append(widget)
    found = []
    for widgets in rows.values():
        for at, first in enumerate(widgets):
            for second in widgets[at + 1:]:
                shared = first.geometry().intersected(second.geometry())
                if shared.width() > 2 and shared.height() > 2:
                    found.append(f"{_name(first)} lies over {_name(second)}")
    return found


def _pages(root: QWidget):
    """Every page tab and mode button that ``root`` shows now: who owns it, its name, and how to open it."""

    for bar in root.findChildren(QTabBar):
        if bar.isVisible() and bar.count() > 1:
            for index in range(bar.count()):
                if bar.isTabVisible(index) and bar.isTabEnabled(index):
                    yield id(bar), bar.tabText(index), lambda bar=bar, index=index: bar.setCurrentIndex(index)
    for button in root.findChildren(QAbstractButton):
        if button.isVisible() and button.isEnabled() and (button.property("modeButton") or button.property("pageTab")):
            yield id(button.parent()), button.text(), button.click
    pages = getattr(root, "section_nav_list", None)
    if isinstance(pages, QListWidget) and pages.isVisible():
        for row in range(pages.count()):
            yield id(pages), pages.item(row).text(), lambda row=row: pages.setCurrentRow(row)


def every_page(window: QWidget, tool_keys, wait) -> dict[str, list[str]]:
    """Open every page of every tool in ``window`` and name what does not fit on it."""

    found: dict[str, list[str]] = {}

    def opening() -> bool:
        return any(label.text() == "Opening tool..." and label.isVisible() for label in window.findChildren(QLabel))

    def settle() -> None:
        wait(0.2)
        wait(10.0, lambda: not opening())

    def look(path: tuple[str, ...], opened: set) -> None:
        page = window.tool_stack.currentWidget()
        for _attempt in range(6):
            wrong = cut_texts(page) + uneven_controls(page) + overlapping_controls(page)
            if not wrong:
                break
            wait(0.5)  # A page that is still taking its size is measured again.
        known = {line for lines in found.values() for line in lines}
        found[" > ".join(path)] = [line for line in wrong if line not in known]
        if len(path) > 4:
            return
        for owner, name, show in list(_pages(page)):
            if (owner, name) not in opened:
                opened.add((owner, name))
                show()
                settle()
                look((*path, name), opened)

    for key in tool_keys:
        window._activate_tool_key(key)
        wait(8.0, lambda: not window._any_tool_loading())
        settle()
        look((key,), set())
    return found


def main(folder: str, width: str, height: str) -> None:
    """Run in a process of its own: a window of the given size on a screen with room for it."""

    import json
    import os
    import time
    from pathlib import Path

    os.environ["CDMW_GUI_STARTUP_SMOKE"] = "1"
    from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

    app = QApplication([])
    QMessageBox.exec = lambda *_args, **_options: 0
    QDialog.exec = lambda *_args, **_options: 0

    from cdmw.app.events import AppEventBus
    from cdmw.services.service_container import ServiceContainer
    from cdmw.services.settings_service import create_settings
    from cdmw.ui.main_window import MainWindow
    from cdmw.ui.shell.app_context import AppContext
    from cdmw.ui.shell.compact.registry import COMPACT_TOOL_SPECS
    from cdmw.ui.shell.theme_controller import apply_app_theme

    def wait(seconds: float, until=None) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end and not (until is not None and until()):
            app.processEvents()
            time.sleep(0.005)

    settings = create_settings(settings_file_path=Path(folder) / "fit.cfg")
    apply_app_theme(app, settings, "graphite")
    window = MainWindow(app_context=AppContext(
        settings=settings, services=ServiceContainer.create_default(settings=settings), event_bus=AppEventBus()))
    window.resize(int(width), int(height))
    window.show()
    wait(1.0)
    # The Rust pages draw themselves; their own tests measure them.
    drawn_by_rust = {"new_item", "mesh_editor", "mod_management"}
    keys = [spec.key for spec in COMPACT_TOOL_SPECS if spec.key not in drawn_by_rust] + ["settings"]
    result = {"size": [window.width(), window.height()], "pages": every_page(window, keys, wait)}
    (Path(folder) / "fit.json").write_text(json.dumps(result), encoding="utf-8")
    os._exit(0)


if __name__ == "__main__":
    import sys

    main(*sys.argv[1:])
