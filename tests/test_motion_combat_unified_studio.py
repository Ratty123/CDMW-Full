"""Slice 1 tests for the unified Moves & Animation Studio and Sequencer layout."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QSplitter

from cdmw.services.chart_rig_service import ChartCatalogEntry
from cdmw.services.motion_mod_draft import MotionModDraft
from tests.test_motion_combat_timeline import _Names
from tests.test_motion_combat_hosting import _window
from tools.placement_studio.motion_services import MotionServices


@pytest.fixture
def qt_app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def unified_studio(qt_app, monkeypatch, tmp_path):
    from tests.test_motion_combat_timeline import ATTACK, SOUND
    from tests.test_combat_payload_codecs import _event
    from tests import test_action_chart_binary as fixtures
    from cdmw.core.action_chart_binary import FRAME_EVENT_SIZES, decode_action_chart
    import struct

    attack = _event(ATTACK, **{"attack id": 0x1234})
    sound = bytearray(FRAME_EVENT_SIZES[SOUND])
    struct.pack_into("<5H", sound, 0, SOUND, 0, 0, 0x100, 0xFFFF)
    struct.pack_into("<I", sound, 196, 0xABCD)
    monkeypatch.setattr(fixtures, "frame_events", lambda: attack + bytes(sound))
    data = bytearray(fixtures.chart_bytes())
    chart = decode_action_chart(bytes(data))
    first, second = chart.animations[0].events
    struct.pack_into("<ffI", data, first.offset, 0.1, -1.0, len(attack) // 4)
    struct.pack_into("<ffI", data, second.offset, 0.3, 0.6, 0)
    chart_bytes = bytes(data)

    draft = MotionModDraft.load(tmp_path / "draft.json")
    path = "actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac"
    boss_path = "actionchart/bin__/upperaction/2_mon/wolf_upper.paac"
    entries = (
        ChartCatalogEntry(path, "Sword Upper", "1_pc/1_phm", "character/model/1_pc/1_phm/phm_01.pab", "clips", "Kliff", ("Kliff",)),
        ChartCatalogEntry(boss_path, "Wolf Upper", "2_mon", "character/model/2_mon/wolf/wolf.pab", "clips", "", ()),
    )
    files = {path: chart_bytes, boss_path: chart_bytes}
    services = MotionServices(
        draft=lambda: draft,
        read_file=lambda p: (lambda: files.get(p)),
        sound_names=lambda: (lambda: _Names()),
        chart_catalog=lambda: (lambda _cancelled: entries),
    )
    window = _window(monkeypatch, tmp_path, services)
    monkeypatch.setattr(type(window), "_run_combat_job",
                        lambda self, attr, name, work, ready: ready(work(lambda: False, None), ""))
    yield window, draft, path, boss_path
    window._close_speed_draft()
    window.close()
    window.deleteLater()


def test_first_page_asks_what_to_do_and_each_task_opens_its_page(unified_studio):
    window, _draft, _path, _boss = unified_studio
    start = window._task_start
    assert window._side_stack.currentWidget() is start
    assert set(start.buttons) == {"carry", "speed", "animate", "events", "advanced"}

    start.buttons["carry"].click()
    assert window._side_stack.currentWidget() is window._task_pages
    assert window._lower.currentWidget() is window._carry_tab_page
    for task, page in (("speed", "speed"), ("animate", "animate"), ("events", "moves")):
        window._task_pages.back_button.click()
        assert window._side_stack.currentWidget() is start
        start.buttons[task].click()
        assert window._side_stack.currentWidget() is window._task_pages
        assert window._lower.currentWidget() is window._tab_page("animations")
        assert window._animation_switch.value() == page
    window.show_tasks()
    start.buttons["advanced"].click()
    assert window._lower.currentWidget() is window._tab_page("advanced")


def test_four_tabs_and_carry_subpages_structure(unified_studio):
    window, _draft, _path, _boss = unified_studio
    tabs = [window._lower.tabText(i) for i in range(window._lower.count())]
    assert tabs == ["Carry && Fit", "Moves && Animation", "Your mod", "Advanced"]
    assert tuple(window._carry_fit_switch.buttons) == ("carry", "armour", "replace", "timing")

    window.show_carry_page("replace")
    assert window._carry_fit_switch.value() == "replace"
    assert window._carry_fit_stack.currentIndex() == 2

    window.show_carry_page("timing")
    assert window._carry_fit_switch.value() == "timing"
    assert window._timing_plot.isVisibleTo(window)
    assert not window._sequencer_dock.isVisibleTo(window)


def test_sequencer_layout_and_context_aware_header(unified_studio):
    window, _draft, _path, _boss = unified_studio
    window.show_carry_page()
    assert isinstance(window._main_splitter, QSplitter)
    assert window._main_splitter.orientation() == Qt.Orientation.Vertical
    assert window._main_splitter.widget(1) is window._sequencer_dock
    assert window._header_carry_controls.isVisibleTo(window)
    assert not window._header_move_controls.isVisibleTo(window)
    assert not window._sequencer_dock.isVisibleTo(window)

    window._lower.setCurrentWidget(window._tab_page("animations"))
    assert tuple(window._animation_switch.buttons) == ("moves", "event", "animate", "speed")
    assert not window._header_carry_controls.isVisibleTo(window)
    assert window._header_move_controls.isVisibleTo(window)
    assert window._sequencer_dock.isVisibleTo(window)
    assert window._combat_footer.isVisibleTo(window)
    # Inspector is relocated out of the footer into Moves & Animation > Event
    assert window._combat_inspector_page.findChild(type(window._combat_timeline)) is None
    assert not window._combat_footer.isAncestorOf(window._combat_apply_button)
    assert window._combat_inspector_page.isAncestorOf(window._combat_apply_button)

    window._lower.setCurrentWidget(window._tab_page("mod"))
    assert not window._header_carry_controls.isVisibleTo(window)
    assert not window._header_move_controls.isVisibleTo(window)
    assert not window._sequencer_dock.isVisibleTo(window)

    window._lower.setCurrentWidget(window._tab_page("advanced"))
    assert window._header_carry_controls.isVisibleTo(window)
    assert not window._header_move_controls.isVisibleTo(window)


def test_clicking_timeline_bar_auto_focuses_event_inspector_and_updates_headers(unified_studio):
    window, _draft, path, _boss = unified_studio
    window._lower.setCurrentWidget(window._tab_page("animations"))
    assert window._animation_switch.value() == "moves"
    assert "Sword Upper" in window._header_move_label.text()
    assert "Sword Upper" in window._moves_active_label.text()

    attack = window._combat_timeline.tracks().track("attack")[0]
    window._combat_timeline.select(attack)
    assert window._animation_switch.value() == "event"
    assert window._animation_stack.currentWidget() is window._combat_inspector_page
    assert window._combat_field_box.count() >= 1


def test_animate_subtab_shows_both_timelines_together(unified_studio):
    window, _draft, _path, _boss = unified_studio
    window.show_animate_page()
    assert window._sequencer_dock.isVisibleTo(window)
    assert window._combat_footer.isVisibleTo(window)
    assert window._key_timeline.isVisibleTo(window)


def test_unified_moves_browser_modes_auto_preview_and_compat_aliases(unified_studio, monkeypatch):
    window, _draft, path, _boss = unified_studio
    window._lower.setCurrentWidget(window._tab_page("animations"))
    assert tuple(window._moves_source_switch.buttons) == ("playable", "charts", "clips")
    assert window._moves_source_switch.value() == "playable"
    assert window._playable_chart_box.count() == 1
    assert window._playable_move_list.count() >= 2

    played = []
    monkeypatch.setattr(window, "_play_chart_path_in_3d", lambda p: played.append(p))
    window._playable_move_list.setCurrentRow(1)
    assert played == [path]

    # Compatibility aliases route cleanly
    window._show_animation_page("charts")
    assert window._animation_switch.value() == "moves"
    assert window._moves_source_switch.value() == "charts"

    window._show_animation_page("browse")
    assert window._animation_switch.value() == "moves"
    assert window._moves_source_switch.value() == "clips"

    window._show_animation_page("replace")
    assert window._lower.currentWidget() is window._carry_tab_page
    assert window._carry_fit_switch.value() == "replace"

    window._show_animation_page("timing")
    assert window._lower.currentWidget() is window._carry_tab_page
    assert window._carry_fit_switch.value() == "timing"


def test_standalone_moves_browser_defaults_to_raw_clips(qt_app, monkeypatch, tmp_path):
    window = _window(monkeypatch, tmp_path, None)
    try:
        window._lower.setCurrentWidget(window._tab_page("animations"))
        assert window._moves_source_switch.value() == "clips"
        assert "game archives" in window._playable_status.text()
    finally:
        window.close()
        window.deleteLater()


def test_slice2_grouped_timeline_sounds_add_and_inspector(unified_studio):
    window, _draft, _path, _boss = unified_studio
    window._lower.setCurrentWidget(window._tab_page("animations"))
    tracks = window._combat_timeline.tracks()
    assert tracks is not None
    assert len(tracks.track("sounds")) >= 1

    # Show all lanes & switch time unit
    window._timeline_show_empty_box.setChecked(True)
    assert window._combat_timeline._show_empty_lanes is True
    window._timeline_unit_switch.buttons["frames"].click()
    assert window._combat_timeline._time_unit == "frames"

    # Populate + Add at playhead menu safely
    window._populate_combat_add_menu()
    assert not window._combat_add_menu.isEmpty()

    # Click Attack bar -> Event Inspector opens with Raw section folded
    attack_bar = tracks.track("attack")[0]
    window._on_combat_bar_clicked(attack_bar)
    assert window._animation_switch.value() == "event"
    assert not window._combat_raw_section.expanded()


def test_duration_mismatch_banner_and_contextual_undo_redo(unified_studio):
    from tests.test_placement_studio_animation_editor import _clip

    window, draft, path, _boss = unified_studio
    window._lower.setCurrentWidget(window._tab_page("animations"))
    tracks = window._combat_timeline.tracks()
    assert tracks is not None
    attack_bar = tracks.track("attack")[0]

    # Queue a timeline edit -> Ctrl+Z (Undo) / Ctrl+Y (Redo) contextual history
    assert window._queue_combat_edit({
        "type": "value",
        "field": attack_bar.begin_field,
        "value": round(attack_bar.begin + 0.05, 4),
        "animation": attack_bar.animation,
        "item": attack_bar.item,
    })
    assert window._can_undo_combat()
    window._undo()
    assert not draft.combat_entries()
    assert window._can_redo_combat()
    window._redo()
    assert len(draft.combat_entries()) == 1

    # Clip duration differs from chart move duration -> Sync banner appears & scales
    window.show_animate_page()
    base = _clip()
    window._begin_clip_edit(base, "fast_clip", None, f"character/motion/{tracks.clip}")
    window._edit_speed.setValue(2.0)  # halves duration 1.0s -> 0.5s
    clip_fast = _clip()
    window._clip_edit_ready((window._clip_edit, clip_fast), "")
    assert not window._duration_sync_bar.isHidden()

    before_edits = len(draft.combat_entries()[0].edits)
    window._duration_sync_scale_button.click()
    after_edits = draft.combat_entries()[0].edits
    assert len(after_edits) > before_edits
    assert any(e.get("field") == "animation.end_time" for e in after_edits)

    # Dismiss hides banner for this mismatch key
    window._duration_sync_dismiss_button.click()
    assert window._duration_sync_bar.isHidden()


def test_full_height_inspector_compact_buttons_and_collapsible_timeline(unified_studio, qt_app):
    window, _draft, _path, _boss = unified_studio
    window.resize(1360, 860)
    window.show()
    qt_app.processEvents()

    window.show_animate_page()
    qt_app.processEvents()

    # Right inspector spans full height beside viewport + sequencer dock.
    assert window._body_splitter.widget(0) is window._main_splitter
    assert window._body_splitter.widget(1) is window._side_stack
    assert window._side_stack.currentWidget() is window._task_pages
    assert window._lower.height() > window._main_splitter.widget(0).height()

    # Primary buttons stay compact rather than stretching across the full inspector width.
    assert window._get_animation_button.width() < window._lower.width() * 0.7
    assert window._clip_edit_add_button.width() < window._lower.width() * 0.7

    # Timeline collapse button folds/unfolds the timeline while keeping the dock bar visible.
    assert window._timeline_collapse_button.text() == "Hide"
    assert not window._combat_timeline_scroll.isHidden()
    window._timeline_collapse_button.click()
    assert window._timeline_collapse_button.text() == "Show"
    assert window._combat_timeline_scroll.isHidden()
    assert window._key_timeline.isHidden()
    assert window._sequencer_dock.isVisibleTo(window)

    window._timeline_collapse_button.click()
    assert window._timeline_collapse_button.text() == "Hide"
    assert not window._combat_timeline_scroll.isHidden()
    assert window._key_timeline.isVisibleTo(window)
