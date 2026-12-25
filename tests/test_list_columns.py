"""Lists show the columns that fit, the important ones first, and leave the rest of the window to the view."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QMenu, QPushButton, QSplitter, QTreeWidget,
                               QTreeWidgetItem, QWidget)

from cdmw.ui import layout_persistence
from cdmw.ui.list_columns import (FITTING_TEXT, ListBesideView, ListColumns, columns_that_fit, list_pane_width,
                                  widths_in_room)
from cdmw.ui.table_coherence import fit_resizable_columns
from cdmw.ui.wrapping_layout import BesideOrBelow, WrappingLayout


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def settings(tmp_path, monkeypatch):
    store = QSettings(str(tmp_path / "layout.ini"), QSettings.Format.IniFormat)

    class Policy:
        pass

    policy = Policy()
    policy.settings = store
    policy.splitters_enabled = lambda: False
    monkeypatch.setattr(layout_persistence, "layout_policy", lambda: policy)
    return store


@pytest.fixture
def tree(app, settings):
    view = QTreeWidget()
    view.setHeaderLabels(["File", "Kind", "Folder", "Notes"])
    for number in range(4):
        QTreeWidgetItem(view, [f"sword_{number}.pac", "Mesh", "character/model/1_pc/1_phm/weapon/sword", ""])
    yield view
    view.close()
    view.deleteLater()


def _show(app, view, width: int) -> None:
    view.resize(width, 200)
    view.show()
    app.processEvents()


def _shown(view) -> list[int]:
    return [column for column in range(view.columnCount()) if not view.isColumnHidden(column)]


def test_the_most_important_columns_are_kept():
    needed = (100, 80, 300, 60)
    assert columns_that_fit(needed, (0, 1, 2, 3), 1000) == {0, 1, 2, 3}
    assert columns_that_fit(needed, (0, 1, 2, 3), 200) == {0, 1}
    # A column that does not fit ends the row: a less important one never takes its place.
    assert columns_that_fit(needed, (0, 2, 3), 200) == {0}
    # A long column may be cut to its least width before it is left out.
    assert columns_that_fit(needed, (0, 2, 3), 260, least={2: 90}) == {0, 2, 3}
    assert columns_that_fit(needed, (0, 1, 2, 3), 1000, empty={1}) == {0, 2, 3}
    # There is always one column.
    assert columns_that_fit(needed, (0, 1), 10, empty={0}) == {0}


def test_long_columns_give_way_and_the_named_columns_take_spare_room():
    assert widths_in_room({0: 100, 1: 80}, 400) == {0: 100, 1: 300}
    assert widths_in_room({0: 100, 1: 80}, 400, spare=(0,)) == {0: 320, 1: 80}
    assert widths_in_room({0: 100, 1: 80, 2: 20}, 301, spare=(0, 1)) == {0: 151, 1: 130, 2: 20}
    assert widths_in_room({0: 100, 1: 300}, 250, least={1: 90}) == {0: 100, 1: 150}
    # Never below the least width, and never a column the user sized.
    assert widths_in_room({0: 100, 1: 300}, 120, least={1: 90}) == {0: 100, 1: 90}
    assert widths_in_room({0: 100, 1: 300}, 250, least={0: 40, 1: 90}, fixed={1}) == {0: 40, 1: 300}


def test_a_wider_list_shows_more_and_never_scrolls_sideways(app, tree):
    columns = ListColumns(tree, "test_files", (0, 1, 2, 3), least={2: 12}, spare=0)
    _show(app, tree, 60)
    fit_resizable_columns(tree)
    # At which width a column joins depends on the font, the order in which they do does not.
    seen = []
    for width in range(60, 900, 20):
        _show(app, tree, width)
        columns.apply()
        if _shown(tree) not in seen:
            seen.append(_shown(tree))
    assert seen == [[0], [0, 1], [0, 1, 2]]
    for width in (320, 900, 200, 640):
        _show(app, tree, width)
        columns.apply()
        assert sum(tree.columnWidth(column) for column in _shown(tree)) == tree.viewport().width()
    # "Notes" has no text in any row.
    assert _shown(tree) == [0, 1, 2]


def test_what_the_user_picks_stays(app, tree, settings):
    columns = ListColumns(tree, "test_files", (0, 1, 2), spare=0)
    _show(app, tree, 900)
    fit_resizable_columns(tree)
    assert columns.picked() is None

    menu = QMenu()
    columns.fill_menu(menu)
    entries = {action.text(): action for action in menu.actions() if action.text()}
    assert list(entries) == [FITTING_TEXT, "File", "Kind", "Folder", "Notes"]
    assert entries[FITTING_TEXT].isChecked() and not entries["Notes"].isChecked()
    entries["Notes"].trigger()
    assert _shown(tree) == [0, 1, 2, 3]
    columns.pick({0, 3})
    _show(app, tree, 150)
    assert _shown(tree) == [0, 3]

    again = QTreeWidget()
    again.setHeaderLabels(["File", "Kind", "Folder", "Notes"])
    assert ListColumns(again, "test_files", (0, 1, 2)).picked() == {0, 3}
    columns.pick(None)
    assert columns.picked() is None and settings.value("ui/list_columns/v1/test_files") is None
    again.deleteLater()


def test_the_last_column_cannot_be_hidden(app, tree):
    columns = ListColumns(tree, "test_files", (0,))
    _show(app, tree, 400)
    fit_resizable_columns(tree)
    columns.pick({1})
    menu = QMenu()
    columns.fill_menu(menu)
    assert [action.isEnabled() for action in menu.actions() if action.text() == "Kind"] == [False]


def test_a_column_without_meaning_now_is_neither_shown_nor_offered(app, tree):
    columns = ListColumns(tree, "test_files", (0, 1, 2), also_empty=(3,))
    _show(app, tree, 900)
    fit_resizable_columns(tree)
    columns.pick({0, 1, 2})
    columns.leave_out({1})
    assert _shown(tree) == [0, 2]
    menu = QMenu()
    columns.fill_menu(menu)
    assert "Kind" not in [action.text() for action in menu.actions()]
    columns.leave_out(())
    assert _shown(tree) == [0, 1, 2]


def test_a_dragged_column_keeps_its_width(app, tree):
    columns = ListColumns(tree, "test_files", (0, 1, 2), least={2: 12}, spare=0)
    _show(app, tree, 900)
    fit_resizable_columns(tree)
    tree.header().resizeSection(1, 140)
    _show(app, tree, 1000)
    columns.apply()
    assert tree.columnWidth(1) == 140
    # Showing or hiding a column is not a drag.
    tree.setColumnHidden(0, True)
    tree.setColumnHidden(0, False)
    assert tree.header()._cdmw_user_resized == {1}


def test_the_view_beside_a_list_gets_the_room_the_list_does_not_need(app, tree):
    columns = ListColumns(tree, "test_files", (0, 1, 2), least={2: 12}, spare=0)
    splitter = QSplitter(Qt.Orientation.Horizontal)
    pane = QWidget()
    row = QHBoxLayout(pane)
    row.setContentsMargins(8, 8, 8, 8)
    row.addWidget(tree)
    splitter.addWidget(pane)
    splitter.addWidget(QLabel("view"))
    beside = ListBesideView(splitter, 0, lambda: list_pane_width(tree, pane))
    splitter.resize(2000, 300)
    splitter.show()
    fit_resizable_columns(tree)
    app.processEvents()
    beside.fit()
    app.processEvents()
    uncut = splitter.sizes()[0]
    assert uncut == list_pane_width(tree, pane) < 1000
    splitter.resize(600, 300)
    app.processEvents()
    beside.fit()
    assert splitter.sizes()[0] <= 300
    # A width the user dragged stays.
    splitter.setSizes([260, 340])
    dragged = splitter.sizes()[0]
    splitter.splitterMoved.emit(dragged, 1)
    splitter.resize(2000, 300)
    app.processEvents()
    beside.fit()
    assert splitter.sizes()[0] == dragged
    splitter.close()
    assert columns.shown()


def test_two_blocks_stand_beside_each_other_only_in_a_wide_window(app):
    picture, facts = QLabel("picture"), QLabel("facts")
    both = BesideOrBelow(picture, facts, beside=700, second_width=300)
    both.resize(900, 400)
    both.show()
    app.processEvents()
    assert both.stands_beside() and facts.width() == 300 and facts.y() == picture.y()
    # Standing beside each other must not keep the window from getting narrow again.
    assert both.minimumSizeHint().width() < 400
    both.resize(500, 400)
    app.processEvents()
    assert not both.stands_beside() and facts.y() > picture.y() and facts.width() == 500
    both.close()


def test_a_growing_field_takes_the_rest_of_its_line_up_to_its_most(app):
    host = QWidget()
    line = WrappingLayout(host)
    field, button = QLabel("Search"), QPushButton("Go")
    field.setMinimumWidth(100)
    line.add_growing(field, 400)
    line.addWidget(button)
    host.resize(330, 60)
    host.show()
    app.processEvents()
    assert button.geometry().right() == 329 and field.width() > 200
    host.resize(1200, 60)
    app.processEvents()
    assert field.width() == 400
    host.close()
