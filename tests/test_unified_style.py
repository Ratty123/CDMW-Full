"""One look: the same height for every control at every text size, and one place that says so."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from cdmw.ui.button_icons import icon_button
from cdmw.ui.display_scaling import ensure_app_display_scaling
from cdmw.ui.layout_metrics import layout_metrics
from cdmw.ui.next_step import mark_main_button
from cdmw.ui.page_header import NoteLabel, cell_tint, set_tone, use_page_tabs
from cdmw.ui.themes import UI_THEME_SCHEMES, build_app_stylesheet, get_theme
from cdmw.ui.unified_style import PANEL_STEP, _contrast
from cdmw.ui.window_look import WINDOW_MARGIN, even_window
from cdmw.ui.work_progress import WorkProgressBar
from cdmw.ui.wrapping_layout import WholeItemsLayout, WrappingLayout

ROOT = Path(__file__).resolve().parents[1]
PAGES = [ROOT / "cdmw" / "ui", *(ROOT / "tools" / tool for tool in ("placement_studio", "translation_studio", "format_explorer"))]


@pytest.fixture()
def app():
    app = QApplication.instance() or QApplication([])
    font, style_sheet, theme = app.font(), app.styleSheet(), app.property("_cdmw_theme_key")
    ensure_app_display_scaling(app)
    yield app
    app.setFont(font)
    app.setStyleSheet(style_sheet)
    app.setProperty("_cdmw_theme_key", theme)


def _dress(app: QApplication, points: int, *, theme: str = "graphite", density: str = "compact") -> None:
    font = app.font()
    font.setPointSize(points)
    app.setFont(font)
    app.setProperty("_cdmw_theme_key", theme)
    app.setStyleSheet(build_app_stylesheet(theme, base_font_size=points, density_key=density))


def _row_of_controls() -> tuple[QWidget, dict[str, QWidget]]:
    page = QWidget()
    row = QHBoxLayout(page)
    with_menu, with_icon, tool, flat = QPushButton("Export"), QPushButton("Save"), QToolButton(), QToolButton()
    with_menu.setMenu(QMenu(with_menu))
    picture = QPushButton().style().standardIcon(QPushButton().style().StandardPixmap.SP_DialogSaveButton)
    with_icon.setIcon(QIcon(picture))
    tool.setText("Find by...")
    flat.setText("More")
    flat.setAutoRaise(True)
    fold = QToolButton()
    fold.setObjectName("SectionToggle")
    fold.setText("Details")
    combo = QComboBox()
    combo.addItem("All files")
    volume = QDoubleSpinBox()
    volume.setProperty("cleanField", True)
    controls = {
        "button": QPushButton("Open..."), "button with a menu": with_menu, "button with an icon": with_icon,
        "tool button": tool, "flat tool button": flat, "fold": fold, "field": QLineEdit("sword"),
        "drop-down": combo, "number": QSpinBox(), "decimal number": QDoubleSpinBox(), "volume": volume,
    }
    for control in controls.values():
        row.addWidget(control)
    return page, controls


def _settle(app: QApplication) -> None:
    for _ in range(6):
        app.processEvents()


@pytest.mark.parametrize("density", ["compact", "comfortable"])
@pytest.mark.parametrize("points", [7, 9, 11, 14])
def test_every_kind_of_control_has_the_one_height(app, points: int, density: str) -> None:
    _dress(app, points, density=density)
    page, controls = _row_of_controls()
    try:
        page.show()
        _settle(app)
        wanted = layout_metrics(density, points).control_height
        assert {name: control.height() for name, control in controls.items()} == dict.fromkeys(controls, wanted)
        assert len({control.y() for control in controls.values()}) == 1
    finally:
        page.close()


def test_controls_are_24_pixels_and_rows_22_at_the_usual_size(app) -> None:
    metrics = layout_metrics("compact", 9)
    assert (metrics.control_height, metrics.row_height) == (24, 22)
    _dress(app, 9)
    rows = QListWidget()
    rows.addItems(["one", "two"])
    try:
        rows.show()
        _settle(app)
        assert rows.visualItemRect(rows.item(0)).height() == 22
    finally:
        rows.close()


@pytest.mark.parametrize("key", sorted(UI_THEME_SCHEMES))
def test_a_panel_stands_out_from_the_window_or_has_a_line_around_it(key: str) -> None:
    theme = get_theme(key)
    step = _contrast(theme["window"], theme["surface"])
    if step < 1.1:
        assert f"border: 1px solid {theme['border']}" in build_app_stylesheet(key)
    else:
        assert step >= PANEL_STEP - 0.03


def test_the_style_sheet_has_no_svg_pictures() -> None:
    # The packaged program has no plugin that reads them: arrows and ticks would be missing there.
    assert ".svg" not in build_app_stylesheet("graphite") + build_app_stylesheet("light")


def test_no_page_sets_a_text_size_of_its_own() -> None:
    """Text sizes follow Settings; a page may only go up or down a step from them."""

    fixed = re.compile(r"font-size: *\d+(\.\d+)?(px|pt)|setPointSizeF?\(\d|setPixelSize\(\d")
    found = [f"{path.relative_to(ROOT)}:{number}: {line.strip()}"
             for folder in PAGES for path in sorted(folder.rglob("*.py")) if path.name != "error_reference_data.py"
             for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1) if fixed.search(line)]
    assert found == []


def test_a_window_gets_the_shared_margin_and_its_spare_height_above_the_buttons(app) -> None:
    dialog = QDialog()
    column = QVBoxLayout(dialog)
    column.setContentsMargins(9, 9, 9, 9)
    column.addWidget(QLabel("Replace the file?"))
    box = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
    column.addWidget(box)
    even_window(dialog)
    margins = column.contentsMargins()
    assert (margins.left(), margins.top(), margins.right(), margins.bottom()) == (WINDOW_MARGIN,) * 4
    assert column.count() == 3 and column.stretch(1) == 1 and column.itemAt(2).widget() is box
    assert box.button(QDialogButtonBox.StandardButton.Save).property("primaryAction") is True
    assert not box.button(QDialogButtonBox.StandardButton.Cancel).property("primaryAction")
    even_window(dialog)  # Shown a second time: nothing is added again.
    assert column.count() == 3


def test_content_that_reaches_the_edge_of_its_window_keeps_doing_so(app) -> None:
    dialog = QDialog()
    column = QVBoxLayout(dialog)
    column.setContentsMargins(0, 0, 0, 0)
    column.addWidget(QListWidget(), 1)
    even_window(dialog)
    assert column.contentsMargins().left() == 0 and column.count() == 1


def test_a_question_without_a_recommended_answer_has_no_coloured_button(app) -> None:
    dialog = QDialog()
    allow = QPushButton("Allow", dialog)
    allow.setDefault(True)
    dialog.setProperty("noMainButton", True)
    mark_main_button(dialog)
    assert not allow.property("primaryAction")
    dialog.setProperty("noMainButton", False)
    mark_main_button(dialog)
    assert allow.property("primaryAction") is True


def test_a_window_keeps_the_main_button_its_code_chose(app) -> None:
    dialog = QDialog()
    export, close = QPushButton("Export", dialog), QPushButton("Close", dialog)
    export.setProperty("primaryAction", True)
    close.setDefault(True)
    mark_main_button(dialog)
    assert not close.property("primaryAction")


def test_cells_and_notes_take_their_colours_from_the_theme(app) -> None:
    for key in ("graphite", "light"):
        app.setProperty("_cdmw_theme_key", key)
        for meaning, name in (("ready", "accent"), ("warning", "warning_text"), ("error", "error")):
            colour = cell_tint(meaning).color()
            assert colour.name() == get_theme(key)[name].lower() and colour.alpha() < 100
        assert cell_tint("plain").style() == Qt.BrushStyle.NoBrush
    note = QLabel("The folder is missing.")
    set_tone(note, "error")
    assert note.property("tone") == "error"
    set_tone(note)
    assert not note.property("tone")


def test_a_note_and_an_idle_progress_bar_take_no_room(app) -> None:
    page = QWidget()
    column = QVBoxLayout(page)
    note, bar = NoteLabel(), WorkProgressBar()
    column.addWidget(note)
    column.addWidget(bar)
    try:
        page.show()
        _settle(app)
        assert note.sizeHint().height() == 0 and not bar.isVisible()
        note.setText("12 files")
        bar.setRange(0, 10)
        bar.setValue(3)
        assert note.sizeHint().height() > 0 and bar.isVisible()
        bar.setValue(10)
        assert not bar.isVisible()
    finally:
        page.close()


def test_a_short_line_leaves_whole_facts_out_and_a_row_of_buttons_wraps(app) -> None:
    line = QWidget()
    facts = WholeItemsLayout(line)
    size, modified, path = QLabel("1.2 MB"), QLabel("2026-12-24"), QLabel("character/model/" * 12)
    facts.add(size, rank=0)
    facts.add(path, rank=2)
    facts.add(modified, rank=1)
    line.resize(220, 24)
    line.show()
    _settle(app)
    try:
        assert size.geometry().width() >= size.sizeHint().width() and modified.geometry().right() <= 220
        assert path.isHidden() or not path.geometry().intersects(line.rect())
    finally:
        line.close()
    bar = QWidget()
    row = WrappingLayout(bar)
    buttons = [QPushButton(text) for text in ("Open Base Color...", "Open Normal...", "Open Material...")]
    for button in buttons:
        row.addWidget(button)
    bar.resize(260, 90)
    bar.show()
    _settle(app)
    try:
        assert all(button.geometry().right() < 260 for button in buttons)
        assert len({button.y() for button in buttons}) > 1
    finally:
        bar.close()


@pytest.mark.parametrize("text, end", [("Main weapon: Sword (right), left hip and right hand", "A"),
                                       ("character/binary/motionblending/sword_move.mo", "B")])
def test_a_choice_that_is_too_long_is_not_cut_in_the_middle_of_a_letter(app, text: str, end: str) -> None:
    _dress(app, 9)
    long, short = QComboBox(), QComboBox()
    long.addItem(text)
    long.resize(160, long.sizeHint().height())
    metrics = long.fontMetrics()
    mode = Qt.TextElideMode.ElideRight if end == "A" else Qt.TextElideMode.ElideMiddle
    # The same picture as a box that holds the shortened text itself.
    pictures = []
    for room in range(100, 150):
        short.clear()
        short.addItem(metrics.elidedText(text, mode, room))
        short.resize(long.size())
        pictures.append(short.grab().toImage())
    assert long.grab().toImage() in pictures
    assert long.currentText() == text


def test_a_button_in_the_corner_of_the_page_tabs_stays_in_sight(app) -> None:
    tabs = QTabWidget()
    shown, hidden = QToolButton(), QToolButton()
    for corner in (shown, hidden):
        tabs.setCornerWidget(corner, Qt.Corner.TopRightCorner)
        corner.setVisible(corner is shown)
        use_page_tabs(tabs, (corner,))
        assert corner.isHidden() is (corner is hidden)


def test_a_button_without_a_name_says_what_it_does(app) -> None:
    button = icon_button("undo", "Undo the last change")
    assert button.text() == "" and not button.icon().isNull()
    assert button.toolTip() == button.accessibleName() == "Undo the last change"
