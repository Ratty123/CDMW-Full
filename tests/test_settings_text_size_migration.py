"""An earlier default text size is lifted to today's once; a chosen size is never touched."""
from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from cdmw.constants import DEFAULT_UI_DATA_FONT_SIZE, DEFAULT_UI_FONT_SIZE, DEFAULT_UI_LOG_FONT_SIZE
from cdmw.services.settings_service import create_settings

UI, LISTS, LOG = "appearance/ui_font_size", "appearance/data_font_size", "appearance/log_font_size"
TODAY = (DEFAULT_UI_FONT_SIZE, DEFAULT_UI_DATA_FONT_SIZE, DEFAULT_UI_LOG_FONT_SIZE)


def _reopened(path, **changes):
    settings = create_settings(settings_file_path=path)
    for key, value in changes.items():
        settings.setValue({"ui": UI, "lists": LISTS, "log": LOG}[key], value)
    settings.sync()
    return settings


def _sizes(settings):
    return tuple(int(settings.value(key)) for key in (UI, LISTS, LOG))


def _saved_before_the_change(path, ui, lists, log):
    path.write_text(
        f"[appearance]\nui_font_size={ui}\ndata_font_size={lists}\nlog_font_size={log}\n", encoding="utf-8")


@pytest.mark.parametrize("saved", [(8, 10, 8), (10, 10, 8)])
def test_a_saved_earlier_default_becomes_the_size_of_today(tmp_path, saved):
    _saved_before_the_change(tmp_path / "cdmw.cfg", *saved)
    assert _sizes(create_settings(settings_file_path=tmp_path / "cdmw.cfg")) == TODAY


@pytest.mark.parametrize("saved", [(8, 8, 8), (12, 12, 11), (9, 10, 8), (8, 11, 8)])
def test_every_other_size_is_a_choice_and_is_kept(tmp_path, saved):
    _saved_before_the_change(tmp_path / "cdmw.cfg", *saved)
    assert _sizes(create_settings(settings_file_path=tmp_path / "cdmw.cfg")) == saved


def test_a_chosen_log_size_survives_the_change_of_the_other_two(tmp_path):
    _saved_before_the_change(tmp_path / "cdmw.cfg", 8, 10, 13)
    assert _sizes(create_settings(settings_file_path=tmp_path / "cdmw.cfg")) == (*TODAY[:2], 13)


def test_the_old_sizes_can_be_chosen_again_afterwards(tmp_path):
    path = tmp_path / "cdmw.cfg"
    _saved_before_the_change(path, 8, 10, 8)
    _reopened(path, ui=8, lists=10, log=8)
    assert _sizes(create_settings(settings_file_path=path)) == (8, 10, 8)


def test_a_first_start_saves_no_sizes_of_its_own(tmp_path):
    settings = create_settings(settings_file_path=tmp_path / "cdmw.cfg")
    assert settings.value(UI, None) is None and settings.value(LISTS, None) is None
