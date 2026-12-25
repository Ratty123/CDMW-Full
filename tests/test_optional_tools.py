"""Asset Research stays out of the navigation until Settings shows it, and nothing leads to a hidden page."""

from __future__ import annotations

import os
import time
from pathlib import Path
from unittest.mock import patch

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication

from cdmw.app.events import AppEventBus
from cdmw.services.service_container import ServiceContainer
from cdmw.services.settings_service import create_settings
from cdmw.ui.main_window import MainWindow
from cdmw.ui.shell.app_context import AppContext
from cdmw.ui.shell.optional_tools import OPTIONAL_TOOL_SETTINGS, tool_is_listed

SETTING = OPTIONAL_TOOL_SETTINGS["research"]


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def open_window(tmp_path: Path, app, preserve_app_appearance):
    windows = []

    def opened(**values):
        settings = create_settings(settings_file_path=tmp_path / f"optional-{len(windows)}.cfg")
        for key, value in values.items():
            settings.setValue(key.replace("__", "/"), value)
        context = AppContext(settings=settings, services=ServiceContainer.create_default(settings=settings),
                             event_bus=AppEventBus())
        with patch.dict(os.environ, {"CDMW_GUI_STARTUP_SMOKE": "1"}):
            window = MainWindow(app_context=context)
            window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            window.show()
            app.processEvents()
        windows.append(window)
        return window

    yield opened
    for window in windows:
        window._finalize_close()
        window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _entry_shown(shell) -> bool:
    rail = not shell.compact_workspace.rail.tool_buttons["research"].isHidden()
    assert shell._tool_window_actions["research"].isVisible() == rail
    return rail


def _current_key(shell) -> str:
    return shell._tool_key_for_widget(shell._current_navigation_widget())


def test_asset_research_is_hidden_and_a_link_that_needs_it_shows_it(open_window) -> None:
    from cdmw.mcp.control_tools import _tools_on_rail

    window = open_window(ui__active_tool_key="research")
    shell = window.shell
    assert not _entry_shown(shell)
    assert _current_key(shell) == "archive_browser"  # last time it was open, now it has no entry
    assert [row["key"] for row in _tools_on_rail(shell) if row.get("hidden")] == ["research"]
    assert not shell.compact_workspace.rail.tool_buttons["text_search"].isHidden()

    window.textures._open_classification_review_for_paths([])
    assert _current_key(shell) == "research"
    assert _entry_shown(shell)
    assert shell.compact_workspace.rail.tool_buttons["research"].isChecked()
    shell._activate_tool_key("archive_browser")
    assert _entry_shown(shell)  # the way back stays until CDMW closes


def test_the_switch_in_settings_decides_at_once(open_window) -> None:
    app = QApplication.instance()
    window = open_window()
    shell = window.shell
    shell.show_settings()
    deadline = time.monotonic() + 20
    while shell.settings_tab.widget_if_created() is None and time.monotonic() < deadline:
        app.processEvents()
    checkbox = shell.settings_tab.widget_if_created().show_asset_research_checkbox
    assert not checkbox.isChecked()

    checkbox.setChecked(True)
    assert _entry_shown(shell)
    assert str(shell.settings.value(SETTING)).lower() == "true"
    shell._activate_tool_key("research")
    checkbox.setChecked(False)
    assert not _entry_shown(shell)


def test_the_saved_switch_shows_it_from_the_start(open_window) -> None:
    window = open_window(preferences__show_asset_research=True, ui__active_tool_key="research")
    assert _entry_shown(window.shell)
    assert _current_key(window.shell) == "research"


def test_only_asset_research_is_optional() -> None:
    from types import SimpleNamespace

    from cdmw.ui.shell.compact.registry import COMPACT_TOOL_SPECS

    shell = SimpleNamespace(settings=SimpleNamespace(value=lambda _key, default: default))
    assert [spec.key for spec in COMPACT_TOOL_SPECS if not tool_is_listed(shell, spec.key)] == ["research"]
