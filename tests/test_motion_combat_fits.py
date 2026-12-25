"""Every page of Motion & Combat in the smallest usual window, with a character and a weapon loaded.

``test_every_tab_fits.py`` opens CDMW without a game, where Motion & Combat only says that it needs one.
"""

from __future__ import annotations

import time

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QScrollArea, QWidget

from tests.test_motion_combat_unified_studio import qt_app, unified_studio  # noqa: F401 - fixtures
from tests.test_unified_style import _dress
from tests.ui_fit import cut_texts, overlapping_controls, uneven_controls
from tools.placement_studio import ui_kit as kit

#: What a window of 1350x870 leaves for the page.
SMALL = (1148, 820)
LARGE = (1700, 960)
#: Full screen on a 3440x1440 screen at 150 %, without the tool list.
WIDE = (2090, 900)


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


@pytest.mark.parametrize("size", [SMALL, LARGE, WIDE], ids=["small", "large", "wide"])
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


@pytest.mark.parametrize("size", [LARGE, WIDE], ids=["large", "wide"])
def test_the_view_gets_the_room_a_wider_window_has(studio, qt_app, size) -> None:  # noqa: F811
    studio.resize(*size)
    studio.show()
    studio.show_carry_page("carry")
    _settle(qt_app, 0.5)
    panel = studio._side_stack.width()
    assert 350 <= panel <= round(size[0] * 0.4)
    assert studio.width() - panel > 0.55 * size[0]


def test_view_and_combo_graph_stand_beside_each_other_only_where_both_have_room(qt_app) -> None:  # noqa: F811
    from tools.placement_studio.window_combat import ViewBesideGraph

    pair = ViewBesideGraph()
    for _index in range(2):
        pair.addWidget(QWidget())
    pair.resize(1400, 700)
    pair.show()
    pair.share_out()
    _settle(qt_app, 0.05)
    assert pair.orientation() == Qt.Orientation.Horizontal
    assert abs(pair.sizes()[0] - pair.sizes()[1]) <= 8
    pair.resize(700, 700)
    _settle(qt_app, 0.05)
    assert pair.orientation() == Qt.Orientation.Vertical
    assert abs(pair.sizes()[0] - pair.sizes()[1]) <= 8
    pair.close()
    pair.deleteLater()


def test_the_cards_of_the_combo_graph_are_as_wide_as_their_names(qt_app) -> None:  # noqa: F811
    from cdmw.core.action_chart_binary import decode_action_chart
    from tests.test_branch_graph import graph_chart
    from tools.placement_studio.combo_graph import ComboGraph, friendly_node_label, graph_model

    data = graph_chart()
    model = graph_model(decode_action_chart(data), data)
    canvas = ComboGraph()
    canvas.resize(1600, 600)
    canvas.show()
    canvas.set_model(model)
    canvas.select_node_index(0)
    _settle(qt_app, 0.05)
    names = [friendly_node_label(node.label) for node in model.nodes]
    assert canvas._box_w >= max(canvas.fontMetrics().horizontalAdvance(name) for name in names)
    canvas.close()
    canvas.deleteLater()
