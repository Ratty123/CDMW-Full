"""Speed & Prefabs dissolved into Motion & Combat, Prefabs & World and Game Tables.

Headless: real widgets over fakes for the archive reads, so the routing, the lazy isolation
of the two promoted tabs, "Add to Your mod" and the 3D playback at a move's factor are
exercised by construction rather than read off the source.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from cdmw.services.animation_speed_service import SpeedCharacter, SpeedFactors, SpeedSet
from cdmw.services.motion_mod_draft import MotionModDraft
from tests.test_action_chart_editor import PATH
from tests.test_speed_prefabs_workspace import _browser, _dialog


@pytest.fixture
def qt_app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture
def draft(monkeypatch, tmp_path):
    from cdmw.services import motion_mod_draft as module

    shared = MotionModDraft.load(tmp_path / "draft.json")
    monkeypatch.setattr(module, "motion_mod_draft", lambda path=None: shared)
    return shared


def test_building_the_workspace_reads_nothing_and_every_page_routes_to_its_host(qt_app):
    browser = _browser()
    workspace = browser.create_speed_workspace()
    assert not browser.shell.tasks and not workspace.loading
    workspace.show_page("tables")
    assert not browser.shell.activated and workspace.current_page() == "tables"
    workspace.show_page("animation")
    assert browser.shell.activated[-1] == "placement_studio" and workspace.current_page() == "animation"
    # Only showing Animation speed read the sets; the tables page read its first table.
    assert [task["status_message"] for task in browser.shell.tasks] == [
        "Reading the aimovespeedinfo table...", "Preparing Speed & Prefabs (experimental)..."]
    assert workspace.tabs.count() == 2  # prefabs and tables remain attached to the hidden workspace


def test_the_prefab_search_reads_only_the_file_index(qt_app, monkeypatch, tmp_path):
    from cdmw.services.action_chart_edit_service import chart_archive_index
    from cdmw.ui.archive_browser import speed_tuning_actions as actions

    read = []
    empty = chart_archive_index(tmp_path, scan=lambda _root: [])
    monkeypatch.setattr(actions, "chart_archive_index", lambda root, **_options: read.append(root) or empty)
    monkeypatch.setattr(actions, "prepare_speed_tuning", lambda *a, **k: pytest.fail("the sets must not be read"))
    browser = _browser()
    workspace = browser.create_speed_workspace()
    workspace.show_page("prefabs")
    workspace.prefab_search_button.click()
    tasks = browser.shell.tasks
    assert tasks[-1]["status_message"] == "Indexing the game's files..."
    index = tasks[-1]["task"](lambda _text: None)
    tasks[-1]["on_complete"](index)
    assert read == ["C:/game"] and tasks[-1]["status_message"] == "Searching prefabs for speed values..."
    assert browser._speed_state["index"] is index and "root" not in browser._speed_state
    workspace.prefab_search_button.click()  # the index is kept: the second search reads it no more
    assert read == ["C:/game"]


def test_add_to_your_mod_queues_the_set_instead_of_writing_a_mod(qt_app, draft):
    from cdmw.ui.archive_browser.speed_tuning_actions import ADD_TO_YOUR_MOD, PreparedSpeedTuning

    browser = _browser()
    workspace = browser.create_speed_workspace()
    assert workspace.export_button.text() == ADD_TO_YOUR_MOD
    browser._queue_speed_set(workspace, PATH, SpeedFactors(1.5), ["actionchart/bin__/other.paac"])
    entry = draft.speed_entries()[0]
    assert (entry.path, entry.factors.set, entry.linked) == (PATH, 1.5, ("actionchart/bin__/other.paac",))
    assert "Your mod" in browser.shell.status[-1][0]
    browser._queue_speed_set(workspace, PATH, SpeedFactors(), [])
    assert draft.empty  # back at 1x: out of the queue
    browser._queue_speed_sets(workspace, [PATH, "actionchart/bin__/upperaction/1_pc/1_phm/dagger_upper.paac"],
                              SpeedFactors(1.0, {"attack": 2.0}))
    assert len(draft.speed_entries()) == 2


def test_archive_speed_command_reopens_queued_factors_without_targeting_all_sets(qt_app, draft):
    from cdmw.ui.archive_browser.speed_tuning_actions import PreparedSpeedTuning
    from tests.test_speed_prefabs_workspace import LINKED, SECOND, _chart

    browser = _browser()
    workspace = browser.create_speed_workspace()
    browser.shell.speed_prefabs_tab = workspace
    workspace._load_set = _chart
    workspace._linked_of = lambda path: ((LINKED, True),)
    workspace._plan = lambda *args: ()
    original = SpeedFactors(1.5, {"attack": 2.0})
    draft.set_speed(PATH, "Sword", original, ())
    browser._open_speed_tuning(PATH)
    browser.shell.tasks[-1]["on_complete"](PreparedSpeedTuning(
        object(), (SpeedCharacter("Kliff", (SpeedSet(PATH, "Sword"), SpeedSet(SECOND, "Dagger"))),)))
    assert workspace.factors() == original and not workspace.linked_paths()
    workspace.set_scope("listed")
    workspace.kind_spins["attack"].setValue(3.0)
    browser._open_speed_tuning(PATH)
    assert workspace.scope() == "set" and workspace.factors() == original and not workspace.linked_paths()
    workspace.export_button.click()
    assert [entry.factors for entry in draft.speed_entries()] == [original]
    workspace.reset_factors()
    workspace.export_button.click()
    assert draft.empty


def test_latest_archive_command_wins_while_motion_and_combat_is_starting():
    from tools.placement_studio.tab import PlacementStudioTab

    pending = SimpleNamespace(_studio=None, _ensure_installed_for_handoff=lambda: None)
    PlacementStudioTab.show_all_charts(pending, PATH)
    PlacementStudioTab.show_speed_page(pending)
    assert pending._speed_requested and pending._chart_requested is None
    PlacementStudioTab.show_all_charts(pending, PATH)
    assert not pending._speed_requested and pending._chart_requested == PATH


def test_choosing_a_move_asks_for_it_at_its_factor(qt_app):
    dialog, _calls = _dialog()
    seen = []
    dialog.move_preview_requested.connect(lambda clip, factor: seen.append((clip, factor)))
    assert dialog.select_set(PATH)
    dialog.move_table.setCurrentCell(0, 0)
    clip = dialog.current_move_clip()
    assert seen[-1] == (clip, 1.0)
    dialog.set_factor_spin.setValue(2.0)
    assert seen[-1] == (clip, 2.0)  # the whole-set factor times the move's own
    dialog.kind_spins["attack"].setValue(1.5)
    dialog.refresh_review()
    assert seen[-1] == (clip, 3.0)


# --- the Placement window side --------------------------------------------------------------------


def _window(monkeypatch, tmp_path, services=None):
    from tests.test_placement_studio_operations import FILES
    from tests.test_placement_studio_task_layout import _open_window
    from tools.placement_studio.window import PlacementStudioWindow

    original = PlacementStudioWindow.__init__

    def init(self, baseline, parent=None, **kwargs):
        kwargs.setdefault("services", services)
        original(self, baseline, parent, **kwargs)

    monkeypatch.setattr(PlacementStudioWindow, "__init__", init)
    return _open_window(monkeypatch, tmp_path, FILES)


def test_standalone_moves_and_speed_says_what_it_needs(qt_app, monkeypatch, tmp_path):
    window = _window(monkeypatch, tmp_path)
    try:
        assert window.windowTitle() == "Motion & Combat"
        window.show_speed_page()
        assert window._animation_stack.currentWidget() is window._speed_page
        assert "needs CDMW's game archives" in window._speed_note.text()
        assert window._speed_workspace is None
    finally:
        window.close()
        window.deleteLater()


def test_the_speed_page_moves_in_and_plays_the_chosen_move_at_its_factor(qt_app, monkeypatch, tmp_path, draft):
    from tools.placement_studio.clips import ClipEntry
    from tools.placement_studio.motion_services import MotionServices

    dialog, _calls = _dialog()
    dialog.detach_page("animation")
    services = MotionServices(speed_page=lambda: (dialog, dialog.page_widget("animation")), draft=lambda: draft)
    window = _window(monkeypatch, tmp_path, services)
    try:
        window.show_speed_page()
        assert window._speed_workspace is dialog and dialog.page_widget("animation").parent() is window._speed_page
        played = []
        monkeypatch.setattr(window, "_play_clip_entry", lambda entry, autoplay=False: played.append(entry.path))
        monkeypatch.setattr(window, "_when_clips_ready", lambda key, action: action())
        clip = "1_pc/1_phm/cd_phm_sword_attack_00.paa"
        window._clip_index = SimpleNamespace(find=lambda path: ClipEntry("character/motion/" + clip, "phm", "", False)
                                             if path.endswith(clip) else None)
        dialog.move_preview_requested.emit(clip, 2.0)
        assert played == ["character/motion/" + clip]
        # The clip arrives: it plays at its factor; a factor change on it only re-times it.
        window._playback_entry = ClipEntry("character/motion/" + clip, "phm", "", False)
        window._playback.clip = object()
        window._apply_speed_preview_rate()
        assert window._playback.speed == 2.0
        dialog.move_preview_requested.emit(clip, 0.5)
        assert window._playback.speed == 0.5 and played == ["character/motion/" + clip]
        window._speed_preview_clip = "other.paa"
        window._apply_speed_preview_rate()
        assert window._playback.speed == 1.0  # a clip from Browse plays at the game's speed
        window._playback.clip = None
    finally:
        window.close()
        window.deleteLater()


def test_your_mod_lists_the_queued_sets_and_start_over_clears_them(qt_app, monkeypatch, tmp_path, draft):
    from PySide6.QtWidgets import QMessageBox

    from tools.placement_studio import save_mod
    from tools.placement_studio.motion_services import MotionServices

    window = _window(monkeypatch, tmp_path, MotionServices(draft=lambda: draft))
    try:
        draft.set_speed(PATH, "Sword", SpeedFactors(1.5, {"attack": 2.0}))
        changes = window._mod_changes()
        assert [change.key for change in changes] == [save_mod.SPEED_TUNING]
        assert changes[0].title == "Animation speed: Sword" and "whole set x1.5" in changes[0].detail[0]
        window._open_mod_tab()
        assert window._mod_list.topLevelItemCount() == 1  # the list followed the draft
        monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
        window._start_over()
        assert draft.empty and window._mod_list.topLevelItemCount() == 0
    finally:
        window._close_speed_draft()
        window.close()
        window.deleteLater()


def test_saving_without_the_archives_says_so_and_writes_nothing(qt_app, monkeypatch, tmp_path, draft):
    from tools.placement_studio import save_mod
    from tools.placement_studio.motion_services import MotionServices

    window = _window(monkeypatch, tmp_path, MotionServices(draft=lambda: draft))
    try:
        draft.set_speed(PATH, "Sword", SpeedFactors(1.5))
        request = save_mod.SaveRequest(name="Fast", folder=tmp_path / "out", include=(save_mod.SPEED_TUNING,))
        outcome = window._run_save(request)
        assert not outcome.saved and "game archives" in outcome.problems[0]
        assert not (tmp_path / "out").exists() and not draft.empty
    finally:
        window._close_speed_draft()
        window.close()
        window.deleteLater()
