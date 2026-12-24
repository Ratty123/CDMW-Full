"""Browse Archives' list takes the width its columns need, and the preview gets the rest."""

from __future__ import annotations

import os
from contextlib import contextmanager
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import QApplication, QMainWindow, QSplitter, QTreeWidget, QWidget

from cdmw.ui import layout_persistence as persistence
from cdmw.ui.archive_browser.header import (
    ARCHIVE_TREE_HIDDEN_KEY,
    ARCHIVE_TREE_SHORT_LIST_KEY,
    ARCHIVE_TREE_USER_SIZED_KEY,
    ArchiveBrowserHeaderMixin,
)
from cdmw.ui.archive_browser.list_sizing import (
    COMPRESSION,
    FIRST_COLUMNS,
    ITEM_NAME,
    NAME,
    PATH,
    ROLE,
    SIZE,
    ArchiveListSizer,
    fitted_widths,
)

_LABELS = ["Name", "Item Name", "Type", "Size", "Compression", "Package", "State", "Path"]


class _Tree(QTreeWidget):
    def compact_hidden_columns(self) -> None:
        pass


class _Archive(ArchiveBrowserHeaderMixin):
    """The part of the Browse page the list's width depends on."""

    def __init__(self, settings: QSettings) -> None:
        self._programmatic = 0
        self.autofits = 0
        self.shell = SimpleNamespace(
            settings=settings, schedule_settings_save=lambda: None,
            _schedule_column_autofit=self._count, _schedule_archive_files_pane_fit_to_columns=self._count,
        )
        self.archive_tree = _Tree()
        self.archive_tree.setHeaderLabels(_LABELS)
        self.archive_tree.header().setStretchLastSection(False)
        self.archive_splitter = QSplitter(Qt.Horizontal)
        self.archive_splitter.setObjectName("archive_splitter")
        controls = QWidget()
        controls.hide()
        self.preview = QWidget()
        for pane in (controls, self.archive_tree, self.preview):
            self.archive_splitter.addWidget(pane)
        self.archive_tree.setMinimumWidth(240)
        self.preview.setMinimumWidth(320)
        self.archive_tree.header().sectionResized.connect(self._handle_archive_tree_section_resized)

    def _count(self) -> None:
        self.autofits += 1

    @contextmanager
    def _archive_tree_header_programmatic(self):
        self._programmatic += 1
        try:
            yield
        finally:
            self._programmatic -= 1

    def _archive_tree_header_change_is_programmatic(self) -> bool:
        return self._programmatic > 0

    def _update_archive_tree_sort_indicator(self) -> None:
        pass


@pytest.fixture
def browse(tmp_path):
    app = QApplication.instance() or QApplication([])
    settings = QSettings(str(tmp_path / "CDMW.cfg"), QSettings.Format.IniFormat)
    archive = _Archive(settings)
    window = QMainWindow()
    window.setCentralWidget(archive.archive_splitter)
    yield archive, window, settings, app
    window.close()
    app.processEvents()


def test_long_columns_give_way_and_short_ones_stay_readable() -> None:
    wanted = {NAME: 300, ITEM_NAME: 200, ROLE: 100, SIZE: 80}
    assert fitted_widths(wanted, 900) == wanted  # nothing is stretched to fill the room
    narrow = fitted_widths(wanted, 520)
    assert sum(narrow.values()) == 520
    assert narrow[ROLE] == 100 and narrow[SIZE] == 80
    assert narrow[NAME] >= 150 and narrow[ITEM_NAME] >= 90
    # A dragged width stays what it was dragged to; the path takes room that is left over.
    assert fitted_widths(wanted, 520, fixed=frozenset({NAME}))[NAME] == 300
    assert fitted_widths({NAME: 300, PATH: 200}, 900)[PATH] == 600


@pytest.mark.parametrize("width", [1350, 1920, 2293])
def test_the_list_is_as_wide_as_its_columns_in_every_window(browse, width) -> None:
    archive, window, _settings, app = browse
    archive._apply_archive_tree_header_settings()
    sizer = ArchiveListSizer(archive, archive.archive_splitter, archive.archive_tree, measure=dict)
    window.resize(width, 800)
    window.show()
    app.processEvents()
    sizer.remeasure()
    shown = [column for column in range(8) if not archive.archive_tree.isColumnHidden(column)]
    assert tuple(shown) == FIRST_COLUMNS
    _controls, pane, preview = archive.archive_splitter.sizes()
    assert pane <= sizer.wanted_pane_width() and preview >= pane - 1


def test_a_saved_wide_list_is_dropped_once_with_the_columns_it_held(browse) -> None:
    archive, window, settings, app = browse
    policy = persistence.UiLayoutPersistence(settings, window)
    key = policy._splitter_key(archive.archive_splitter)
    settings.setValue(key, "[0, 1200, 700]")
    settings.setValue(ARCHIVE_TREE_USER_SIZED_KEY, "0,7")
    # The page is built before the window's layout memory exists.
    archive._apply_archive_tree_header_settings()
    assert settings.value(ARCHIVE_TREE_SHORT_LIST_KEY) and not settings.value(ARCHIVE_TREE_USER_SIZED_KEY)
    assert policy.splitter_sizes(archive.archive_splitter) == []
    # What is chosen after that stays.
    settings.setValue(key, "[0, 600, 1300]")
    archive._apply_archive_tree_header_settings()
    assert policy.splitter_sizes(archive.archive_splitter) == [0, 600, 1300]


def test_a_column_hidden_and_shown_again_gets_the_width_it_needs(browse) -> None:
    archive, _window, settings, _app = browse
    archive._apply_archive_tree_header_settings()
    header = archive.archive_tree.header()
    archive._set_archive_tree_column_visible(COMPRESSION, True)
    header.resizeSection(COMPRESSION, 333)  # dragged
    assert archive._archive_tree_user_sized_columns() == {COMPRESSION}
    archive._set_archive_tree_column_visible(COMPRESSION, False)
    assert archive._archive_tree_user_sized_columns() == set()
    archive._save_archive_tree_header_settings()
    assert str(COMPRESSION) in settings.value(ARCHIVE_TREE_HIDDEN_KEY)
    # An older file can name a hidden column as dragged, with the width 1 it was saved at.
    settings.setValue(ARCHIVE_TREE_USER_SIZED_KEY, str(SIZE))
    widths = ["100"] * 8
    widths[SIZE] = "1"
    settings.setValue("ui/archive_tree_v5_column_widths", ",".join(widths))
    before = header.sectionSize(SIZE)
    archive._apply_archive_tree_header_settings()
    assert header.sectionSize(SIZE) == before
