from __future__ import annotations

import json

import pytest
from PySide6.QtCore import QSettings

from cdmw.services.mesh_editor_layout import (
    MESH_LAYOUT_KEY, load_mesh_layout, save_mesh_layout, validated_mesh_layout,
)


SWITCHES = ["auto_open_parts_on_hover", "tool_names"]


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("switch", SWITCHES)
def test_a_switch_round_trips_with_existing_panel_layout(tmp_path, switch, enabled):
    path = str(tmp_path / "editor.ini")
    settings = QSettings(path, QSettings.Format.IniFormat)
    layout = {switch: enabled, "cdmw_tool_rail": 310.0}
    assert save_mesh_layout(settings, layout)
    settings.sync()
    assert load_mesh_layout(QSettings(path, QSettings.Format.IniFormat)) == layout


@pytest.mark.parametrize("invalid", ["false", 0, None, [], {}])
@pytest.mark.parametrize("switch", SWITCHES)
def test_an_invalid_switch_is_ignored(switch, invalid):
    assert validated_mesh_layout({switch: invalid}) == {}


def test_places_of_the_former_tool_windows_are_dropped():
    saved = {"cdmw_tool_rail": 310.0, "cdmw_pinned_tool_settings": 280.0,
             "floating": {"Viewport": [120.0, 180.0]}}
    assert validated_mesh_layout(saved) == {"cdmw_tool_rail": 310.0}


def test_hover_preference_respects_the_existing_layout_memory_option(tmp_path):
    settings = QSettings(str(tmp_path / "editor.ini"), QSettings.Format.IniFormat)
    layout = {"auto_open_parts_on_hover": False, "cdmw_right_panels": 450.0}
    assert save_mesh_layout(settings, layout)
    settings.setValue("preferences/remember_splitter_sizes", False)
    assert load_mesh_layout(settings) == {}
    assert not save_mesh_layout(settings, {"auto_open_parts_on_hover": True})
    assert json.loads(settings.value(MESH_LAYOUT_KEY)) == layout


def test_parts_list_share_round_trips_and_is_bounded(tmp_path):
    settings = QSettings(str(tmp_path / "editor.ini"), QSettings.Format.IniFormat)
    assert save_mesh_layout(settings, {"parts_share": 0.6})
    assert load_mesh_layout(settings) == {"parts_share": 0.6}
    for invalid in (0, 1, -0.5, "0.5", True, None, float("nan")):
        assert validated_mesh_layout({"parts_share": invalid}) == {}
