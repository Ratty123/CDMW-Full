"""Every page of Asset Research in a small and a large window, with files to show.

``test_every_tab_fits.py`` opens CDMW without a game, where Asset Research only asks for a scan.
"""

from __future__ import annotations

import time

import pytest

from tests.test_research_tab_workflows import research_tab  # noqa: F401 - fixture
from tests.test_unified_style import _dress
from tests.ui_fit import cut_texts, overlapping_controls, uneven_controls


@pytest.fixture
def research(research_tab, monkeypatch):  # noqa: F811
    from PySide6.QtWidgets import QApplication

    from cdmw.ui.display_scaling import ensure_app_display_scaling

    app = QApplication.instance()
    font, style_sheet, theme = app.font(), app.styleSheet(), app.property("_cdmw_theme_key")
    # Qt's offscreen screen is 800 pixels wide, so CDMW would make the window smaller again.
    monkeypatch.setattr("cdmw.ui.display_scaling.fit_window_to_screen", lambda *_args, **_options: None)
    ensure_app_display_scaling(app)
    _dress(app, 9)
    yield research_tab, app
    app.setFont(font)
    app.setStyleSheet(style_sheet)
    app.setProperty("_cdmw_theme_key", theme)


def _settle(app, seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.005)


@pytest.mark.parametrize("size", [(1148, 820), (1700, 960)], ids=["small", "large"])
def test_every_page_of_asset_research_fits(research, size) -> None:
    tab, app = research
    tab.resize(*size)
    tab.show()
    _settle(app, 0.5)
    found = {}
    for notes in (False, True):
        tab.notes_button.setChecked(notes)
        for index in range(tab.tab_widget.count()):
            tab.tab_widget.setCurrentIndex(index)
            for _attempt in range(6):
                _settle(app, 0.15)
                wrong = cut_texts(tab) + uneven_controls(tab) + overlapping_controls(tab)
                if not wrong:
                    break
            if wrong:
                found[(tab.tab_widget.tabText(index), notes)] = wrong
    assert (tab.width(), tab.height()) == size
    assert found == {}


def test_the_lists_of_rebuilt_textures_have_the_page_to_themselves(research) -> None:
    tab, app = research
    tab.resize(1148, 820)
    tab.show()
    tab.tab_widget.setCurrentWidget(tab.texture_tab)
    lists = (tab.mip_tree, tab.normal_tree, tab.budget_file_tree, tab.budget_class_tree,
             tab.budget_group_tree, tab.budget_profile_tree)
    assert [tab.analysis_tabs.widget(index) for index in range(tab.analysis_tabs.count())] == list(lists)
    for tree in lists:
        tab.analysis_tabs.setCurrentWidget(tree)
        _settle(app, 0.1)
        assert tree.isVisible() and tree.width() > 700
