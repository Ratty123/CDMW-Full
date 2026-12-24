"""Every page of Motion & Combat in the smallest usual window, with a character and a weapon loaded.

``test_every_tab_fits.py`` opens CDMW without a game, where Motion & Combat only says that it needs one.
"""

from __future__ import annotations

import time

import pytest
from PySide6.QtWidgets import QScrollArea

from tests.test_motion_combat_unified_studio import qt_app, unified_studio  # noqa: F401 - fixtures
from tests.test_unified_style import _dress
from tests.ui_fit import cut_texts, overlapping_controls, uneven_controls
from tools.placement_studio import ui_kit as kit

#: What a window of 1350x870 leaves for the page.
SMALL = (1148, 820)
LARGE = (1700, 960)


@pytest.fixture
def studio(unified_studio, qt_app, monkeypatch):  # noqa: F811
    from cdmw.ui.display_scaling import ensure_app_display_scaling

    font, style_sheet, theme = qt_app.font(), qt_app.styleSheet(), qt_app.property("_cdmw_theme_key")
    # Qt's offscreen screen is 800 pixels wide, so CDMW would make the window smaller again.
    monkeypatch.setattr("cdmw.ui.display_scaling.fit_window_to_screen", lambda *_args, **_options: None)
    ensure_app_display_scaling(qt_app)
    _dress(qt_app, 9)
    yield unified_studio[0]
    qt_app.setFont(font)
    qt_app.setStyleSheet(style_sheet)
    qt_app.setProperty("_cdmw_theme_key", theme)


def _settle(app, seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.005)


def _pages(window):
    yield "start", window.show_tasks
    for name in ("carry", "armour", "replace", "timing"):
        yield name, lambda name=name: window.show_carry_page(name)
    yield "mod", lambda: window._lower.setCurrentWidget(window._tab_page("mod"))
    for name in ("moves", "event", "animate", "speed"):
        def show(name=name) -> None:
            window._lower.setCurrentWidget(window._tab_page("animations"))
            window._show_animation_page(name)
        yield name, show
    yield "advanced", window.show_advanced_page
    for index in range(1, window._advanced_page_box.count()):
        yield f"advanced {index}", lambda index=index: window._advanced_page_box.setCurrentIndex(index)


@pytest.mark.parametrize("size", [SMALL, LARGE], ids=["small", "large"])
def test_every_page_of_motion_and_combat_fits(studio, qt_app, size) -> None:  # noqa: F811
    studio.resize(*size)
    studio.show()
    _settle(qt_app, 0.3)
    studio.show_advanced_page()  # Builds the page, so that its list of pages is there to walk through.
    found = {}
    for name, show in list(_pages(studio)):
        show()
        _settle(qt_app, 0.1)
        for section in studio.findChildren(kit.Section):
            if section.isVisible() and not section.expanded():
                section.set_expanded(True)
        for _attempt in range(6):
            _settle(qt_app, 0.15)
            wrong = cut_texts(studio) + uneven_controls(studio) + overlapping_controls(studio)
            wrong += [f"{name} is wider than its panel" for area in studio._lower.findChildren(QScrollArea)
                      if area.isVisible() and area.widget() is not None
                      and area.widget().width() > area.viewport().width() + 1]
            if not wrong:
                break
        if wrong:
            found[name] = wrong
    assert (studio.width(), studio.height()) == size
    assert found == {}
