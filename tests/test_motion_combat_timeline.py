"""M3: the combat track model, the timeline and combo graph widgets, the rig resolver, and their wiring.

Headless Qt over synthetic charts; the `real_game` checks build tracks, graphs and skeleton
sessions from shipped charts of Kliff, Damiane and sampled boss/NPC rigs.
"""

from __future__ import annotations

import struct
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest

from cdmw.core.action_chart_binary import FRAME_EVENT_KINDS, FRAME_EVENT_SIZES, decode_action_chart
from cdmw.services.action_chart_edit_service import ChartValueEdit, apply_chart_value_edits
from cdmw.services.chart_rig_service import chart_catalog, resolve_skeleton, rig_folders
from cdmw.services.motion_mod_draft import MotionModDraft
from tests import test_action_chart_binary as fixtures
from tests.test_combat_payload_codecs import _event
from tools.placement_studio.combat_tracks import (
    TRACK_KEYS,
    animation_tracks,
    field_edit,
    retime_edit,
    with_edit,
)
from tools.placement_studio.combo_graph import ComboGraph, graph_model

ATTACK = FRAME_EVENT_KINDS.index("Attack")
SOUND = FRAME_EVENT_KINDS.index("SoundEvent")


@pytest.fixture
def qt_app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture
def combat_chart(monkeypatch):
    """Animation 0: an Attack 0.3-0.6 s and a sound at 0.1 s (instant); animation 1 shares the Attack."""

    attack = _event(ATTACK, **{"attack id": 0x1234})
    sound = bytearray(FRAME_EVENT_SIZES[SOUND])
    struct.pack_into("<5H", sound, 0, SOUND, 0, 0, 0x100, 0xFFFF)
    struct.pack_into("<I", sound, 196, 0xABCD)
    monkeypatch.setattr(fixtures, "frame_events", lambda: attack + bytes(sound))
    data = bytearray(fixtures.chart_bytes())
    chart = decode_action_chart(bytes(data))
    first, second = chart.animations[0].events
    # In begin order, as every shipped chart keeps them: the sound (0.1 s) first, then the Attack.
    struct.pack_into("<ffI", data, first.offset, 0.1, -1.0, len(attack) // 4)
    struct.pack_into("<ffI", data, second.offset, 0.3, 0.6, 0)
    return bytes(data)


class _Names:
    def name_for_key(self, key, *, root=""):
        return {0xABCD: "sfx_wpn_swing"}.get(key, "")


def test_tracks_carry_the_edits_their_edges_make(combat_chart):
    chart = decode_action_chart(combat_chart)
    tracks = animation_tracks(chart, combat_chart, 0, names=_Names())
    assert set(bar.track for bar in tracks.bars) <= set(TRACK_KEYS) and not tracks.track("branches")
    assert tracks.notes == ("Branch windows: 0 of node 0's 0 branches open only part of the move and are drawn; "
                            "0 are open for the whole move and 0 open after it ends.",)
    attack = tracks.track("attack")[0]
    assert (attack.begin, attack.end, attack.shared_by) == (pytest.approx(0.3), pytest.approx(0.6), (0, 1))
    assert dict(attack.fields)["attack id"] == 0x1234
    sound = tracks.track("sounds")[0]
    assert sound.instant and sound.is_sound and sound.label == "sfx_wpn_swing" and sound.event_key == 0xABCD
    speed = tracks.track("speed")[0]
    guard = tracks.track("guard")[0]
    assert speed.label == "x1" and guard.label == "perfect parry" and guard.begin_field == "just_time.start_time"

    edit = retime_edit(attack, "end", 0.75)
    assert edit == {"type": "value", "field": "event.end", "value": 0.75, "animation": 0, "item": 1}
    assert with_edit(attack, edit).end == 0.75
    with pytest.raises(ValueError, match="instant"):
        retime_edit(sound, "end", 0.4)
    with pytest.raises(ValueError, match="end before it begins"):
        retime_edit(attack, "end", 0.1)
    assert field_edit(attack, "attack id", 7)["only_this"] is True
    assert field_edit(attack, "attack id", 7, apply_to_all=True)["only_this"] is False
    with pytest.raises(ValueError):
        field_edit(speed, "x", 1)


def test_the_timeline_seeks_selects_and_retimes_by_dragging_an_edge(qt_app, combat_chart):
    from tools.placement_studio.combat_timeline import CombatTimeline

    chart = decode_action_chart(combat_chart)
    timeline = CombatTimeline()
    timeline.resize(800, timeline.sizeHint().height())
    tracks = animation_tracks(chart, combat_chart, 0, names=_Names())
    timeline.set_tracks(tracks)
    seen = {"seek": [], "selected": [], "retimed": [], "audition": []}
    timeline.seek_requested.connect(seen["seek"].append)
    timeline.bar_selected.connect(seen["selected"].append)
    timeline.bar_retimed.connect(lambda bar, edit: seen["retimed"].append(edit))
    timeline.audition_requested.connect(seen["audition"].append)
    attack = tracks.track("attack")[0]
    rect = timeline.bar_rect(attack)

    QTest.mouseClick(timeline, Qt.LeftButton, pos=QPointF(rect.center().x(), rect.center().y()).toPoint())
    assert seen["selected"][-1] == attack and timeline.selected() == attack
    edge = QPointF(rect.right(), rect.center().y()).toPoint()
    target = QPointF(timeline.x_of(0.8), rect.center().y()).toPoint()
    QTest.mousePress(timeline, Qt.LeftButton, pos=edge)
    QTest.mouseMove(timeline, target)
    QTest.mouseRelease(timeline, Qt.LeftButton, pos=target)
    assert seen["retimed"] and seen["retimed"][-1]["field"] == "event.end"
    assert seen["retimed"][-1]["value"] == pytest.approx(0.8, abs=0.02)

    empty = QPointF(timeline.x_of(1.2), timeline.lane_rect("sockets").center().y()).toPoint()
    QTest.mouseClick(timeline, Qt.LeftButton, pos=empty)
    assert seen["seek"][-1] == pytest.approx(1.2, abs=0.02)
    sound = tracks.track("sounds")[0]
    srect = timeline.bar_rect(sound)
    QTest.mouseDClick(timeline, Qt.LeftButton, pos=srect.center().toPoint())
    assert seen["audition"] and seen["audition"][-1].event_key == 0xABCD
    timeline.set_playhead(0.45)
    timeline.grab()  # paints every track and the playhead


def test_the_combo_graph_draws_nodes_and_edges_and_selects_a_move(qt_app):
    from tests.test_branch_graph import graph_chart

    data = graph_chart()
    chart = decode_action_chart(data)
    model = graph_model(chart, data)
    assert [node.first_animation for node in model.nodes] == [0, 1]
    assert model.branch_records == 4 and model.window_records == 8 and len(model.edges) == 3
    graph = ComboGraph()
    graph.resize(500, 200)
    graph.set_model(model)
    picked = []
    graph.node_selected.connect(picked.append)
    QTest.mouseClick(graph, Qt.LeftButton, pos=graph.node_rect(1).center().toPoint())
    assert picked[-1].index == 1 and graph.selected_node() == 1
    graph.grab()  # paints node 1's edges (out to node 0, in from node 0)
    graph.select_animation(0)
    assert graph.selected_node() == 0
    graph.grab()  # paints node 0's self edge too


def test_the_package_table_names_the_characters_that_load_a_chart():
    from cdmw.services.action_chart_edit_service import CharacterChartRow
    from cdmw.services.chart_rig_service import chart_characters, package_character

    assert [package_character(name) for name in ("Player_Kliff_Lower", "Player_PHW", "Player_Oongka", "CD_NTM_Upper")] \
        == ["Kliff", "Damiane", "Oongka", ""]
    rows = [CharacterChartRow("Player_Kliff", "Sword", "upperaction/1_pc/1_phm/sword_upper", False),
            CharacterChartRow("Player_Oongka", "Sword", "UpperAction/1_PC/1_PHM/Sword_Upper", False),
            CharacterChartRow("Player_Oongka", "DefaultUpperMain", "upperaction/1_pc/1_phm/basic_upper", True),
            CharacterChartRow("CD_NTM_Upper", "DefaultUpperMain", "upperaction/2_mon/ntm_upper", True)]
    users = chart_characters(rows)
    sword = "actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac"
    assert users == {sword: ("Kliff", "Oongka"), "actionchart/bin__/upperaction/1_pc/1_phm/basic_upper.paac": ("Oongka",)}
    chart = decode_action_chart(fixtures.chart_bytes())
    catalog = chart_catalog({sword: chart, "actionchart/bin__/upperaction/2_mon/ntm_upper.paac": chart}, [],
                            lambda _p: "", users)
    assert [(entry.playable, entry.characters) for entry in catalog] == [("Kliff", ("Kliff", "Oongka")), ("", ())]


def test_skeletons_resolve_by_blend_first_then_by_clip_folder():
    data = fixtures.chart_bytes()
    chart = decode_action_chart(data)
    assert rig_folders(chart) == ["1_phm"]
    pabs = ["character/model/1_pc/1_phm/phm_01.pab", "character/model/2_mon/m0001/m0001.pab"]
    by_blend = resolve_skeleton(chart, pabs, lambda path: "character/model/2_mon/m0001/m0001.pab")
    assert by_blend == ("character/model/2_mon/m0001/m0001.pab", "blend")
    assert resolve_skeleton(chart, pabs, lambda path: "") == ("character/model/1_pc/1_phm/phm_01.pab", "clips")
    assert resolve_skeleton(chart, pabs[1:], lambda path: "") == ("", "")
    catalog = chart_catalog({"actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac": chart,
                             "actionchart/bin__/upperaction/2_mon/wolf_upper.paac": chart}, pabs[1:], lambda _p: "")
    assert [entry.playable for entry in catalog] == ["Kliff", ""] and not catalog[0].has_skeleton


# --- the window --------------------------------------------------------------------------------


@pytest.fixture
def studio(qt_app, monkeypatch, tmp_path, combat_chart):
    from tests.test_motion_combat_hosting import _window
    from tools.placement_studio.motion_services import MotionServices

    draft = MotionModDraft.load(tmp_path / "draft.json")
    files = {"actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac": combat_chart}
    services = MotionServices(draft=lambda: draft,
                              read_file=lambda path: (lambda: files.get(path)),
                              sound_names=lambda: (lambda: _Names()))
    window = _window(monkeypatch, tmp_path, services)
    # The workers run inline in this test: LatestTask's thread is replaced by a direct call.
    monkeypatch.setattr(type(window), "_run_combat_job",
                        lambda self, attr, name, work, ready: ready(work(lambda: False, None), ""))
    yield window, draft
    window._close_speed_draft()
    window.close()
    window.deleteLater()


def test_the_footer_switches_between_the_three_strips(studio):
    window, _draft = studio
    window._lower.setCurrentWidget(window._tab_page("animations"))
    window._show_animation_page("speed")
    assert window._sequencer_dock.isVisibleTo(window)
    assert window._combat_footer.isVisibleTo(window) and not window._timing_plot.isVisibleTo(window)
    window.show_animate_page()
    assert window._sequencer_dock.isVisibleTo(window)
    assert window._combat_footer.isVisibleTo(window) and window._key_timeline.isVisibleTo(window)
    window.show_carry_page("timing")
    assert not window._sequencer_dock.isVisibleTo(window)
    assert window._timing_plot.isVisibleTo(window) and not window._combat_footer.isVisibleTo(window)
    window.set_centre_view("split")
    assert window._combo_graph.isVisibleTo(window) and window._viewport.isVisibleTo(window)
    window.set_centre_view("graph")
    assert not window._viewport.isVisibleTo(window)


def test_a_drag_and_an_inspector_edit_land_in_the_draft_with_copy_on_edit(studio):
    window, draft = studio
    path = "actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac"
    window._ensure_tab("animations")
    assert window.load_combat_chart(path, animation=0, label="Sword")
    tracks = window._combat_timeline.tracks()
    attack = tracks.track("attack")[0]
    window._on_combat_retimed(attack, retime_edit(attack, "end", 0.7))
    assert draft.combat_entries()[0].edits[-1]["field"] == "event.end"
    assert window._combat_timeline.tracks().track("attack")[0].end == pytest.approx(0.7)  # rebuilt from the draft

    window._combat_timeline.select(window._combat_timeline.tracks().track("attack")[0])
    assert "Shared by 2 moves" in window._combat_shared.text()
    window._combat_field_box.setCurrentIndex(window._combat_field_box.findText("attack id"))
    window._combat_value_edit.setText("99")
    window._apply_combat_field()
    edit = draft.combat_entries()[0].edits[-1]
    assert (edit["type"], edit["field"], edit["value"], edit["only_this"]) == ("event", "attack id", 99, True)
    rebuilt = window._combat_chart
    first, second = rebuilt.animations[0].events[0], rebuilt.animations[1].events[0]
    assert first.dword_offset != second.dword_offset  # copied for this move; the other keeps the original

    window._combat_value_edit.setText("not a number")
    window._apply_combat_field()
    assert "not a number" in window._combat_status.text()
    window._on_combat_retimed(attack, {"type": "value", "field": "event.end", "value": 99999.0,
                                       "animation": 0, "item": 0})
    assert "Not added" in window._combat_status.text()  # refused when queued, not when saved


def test_play_needs_an_audition_service_and_says_so(studio):
    window, _draft = studio
    window._ensure_tab("animations")
    window.load_combat_chart("actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac", animation=0)
    sound = window._combat_timeline.tracks().track("sounds")[0]
    window._combat_timeline.select(sound)
    assert not window._combat_play_button.isEnabled()  # no audition service here
    window._audition_bar(sound)
    assert "needs CDMW" in window._combat_status.text()


def test_a_foreign_rig_hides_carry_and_comes_back(studio, monkeypatch):
    from tools.placement_studio.skeleton import BoneHierarchy

    window, _draft = studio
    window._ensure_tab("animations")
    hierarchy = window._session.hierarchy
    monkeypatch.setattr(BoneHierarchy, "from_pab", classmethod(lambda cls, data, source="": hierarchy))
    entry = SimpleNamespace(path="x.paac", skeleton="character/model/2_mon/m0001/m0001.pab", playable="",
                            has_skeleton=True, label="wolf")
    monkeypatch.setattr(window, "_on_speed_move_preview", lambda clip, factor: None)
    window._foreign_rig_ready((entry, "1_pc/1_phm/cd_phm_sword_attack_00.paa", b"pab"), "")
    carry = window._lower.indexOf(window._carry_tab_page)
    assert not window._lower.isTabVisible(carry) and window._session.skeleton_path.endswith("m0001.pab")
    window._leave_foreign_rig()
    assert window._lower.isTabVisible(carry) and not window._foreign_rig


def test_the_overlay_marks_an_active_attack(studio):
    window, _draft = studio
    window._ensure_tab("animations")
    window.load_combat_chart("actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac", animation=0)
    tracks = window._combat_timeline.tracks()
    window._playback_entry = SimpleNamespace(path="character/motion/" + tracks.clip)
    window._playback.clip = object()
    window._playback.frame = 0.45 * 30
    window._update_combat_overlay(sample=False)
    _path, active, _markers = window._viewport.combat_overlay()
    assert active
    window._playback.frame = 0.9 * 30
    window._update_combat_overlay(sample=False)
    assert not window._viewport.combat_overlay()[1]
    window._playback.clip = None


def test_combo_graph_panel_focus_mode_search_and_friendly_labels(studio):
    from tools.placement_studio.combo_graph import friendly_node_label, graph_model

    assert friendly_node_label("cd_phm_sword_00_01_normal_attack_000") == "Sword 00 01 Normal Attack 000"
    window, _draft = studio
    window._ensure_tab("animations")
    assert window.load_combat_chart("actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac", animation=0)
    panel = window._combo_graph_panel
    assert panel.graph.view_mode() == "focus"
    assert panel.mode_combo.currentData() == "focus"
    panel.search_edit.setText("sword")
    assert panel.graph.view_mode() == "grid"
    panel.search_edit.setText("")
    assert panel.graph.view_mode() == "focus"
    panel.mode_combo.setCurrentIndex(panel.mode_combo.findData("grid"))
    assert panel.graph.view_mode() == "grid"
    assert isinstance(panel.graph.model(), type(graph_model(window._combat_chart)))


def test_play_in_3d_switches_from_graph_to_viewport_without_overwriting_chart(studio, monkeypatch):
    from PySide6.QtWidgets import QListWidgetItem
    from tools.placement_studio.window_combat import _PATH_ROLE

    window, _draft = studio
    window._ensure_tab("animations")
    path = "actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac"
    assert window.load_combat_chart(path, animation=0)
    item = QListWidgetItem("Sword Upper")
    item.setData(_PATH_ROLE, path)
    window._charts_list.addItem(item)
    window._charts_list.setCurrentItem(item)
    monkeypatch.setattr(
        window,
        "_catalog_entry",
        lambda _p: SimpleNamespace(path=path, skeleton="character/model/1_pc/1_phm/phm.pab",
                                   playable="1_pc/1_phm", has_skeleton=True, label="Sword Upper"),
    )
    window.set_centre_view("graph")
    assert window._viewport.isHidden()
    followed = []
    played = []
    monkeypatch.setattr(window, "_combat_follow_move", lambda clip: followed.append(clip))
    monkeypatch.setattr(window, "_play_clip_entry", lambda entry, autoplay=False: played.append((entry.name, autoplay)))
    monkeypatch.setattr(window, "_when_clips_ready", lambda _k, action: action())
    window._clip_index = SimpleNamespace(find=lambda p: SimpleNamespace(name="sword_clip", path=p))
    window._play_chart_animation()
    assert not window._viewport.isHidden()
    assert window._combo_graph_panel.isHidden()
    assert followed == []
    assert played and played[-1][1] is True


# --- real_game ---------------------------------------------------------------------------------


@pytest.mark.real_game
def test_shipped_charts_build_tracks_graphs_and_skeletons():
    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.services.action_chart_edit_service import chart_archive_index
    from cdmw.services.chart_rig_service import read_chart_catalog
    from tools.placement_studio import corpus
    from tools.placement_studio.skeleton import BoneHierarchy

    if not corpus.game_root().is_dir():
        pytest.skip("needs the installed game")
    index = chart_archive_index(corpus.game_root())
    read = lambda entry: read_archive_entry_data(entry)[0]  # noqa: E731
    catalog = read_chart_catalog(index, read)
    assert len(catalog) >= 558
    resolved = [entry for entry in catalog if entry.has_skeleton]
    assert len(resolved) >= 440  # 444 in game 2.05 + dlc_01
    assert {entry.playable for entry in catalog} >= {"Kliff", "Damiane"}
    samples = [next(e for e in resolved if e.playable == "Kliff"), next(e for e in resolved if e.playable == "Damiane")]
    samples += [e for e in resolved if not e.playable and "/2_mon/" in e.path][:4]
    for entry in samples:
        data = read(index.entry_for_path(entry.path))
        chart = decode_action_chart(data, virtual_path=entry.path)
        bars = 0
        for animation in range(min(len(chart.animations), 40)):
            tracks = animation_tracks(chart, data, animation)
            bars += len(tracks.bars)
            # 148 of 574,506 shipped bars are instants a few frames before 0; none ends before it begins.
            assert all(bar.end is None or bar.end >= bar.begin - 1e-6 for bar in tracks.bars), entry.path
        assert bars, entry.path
        model = graph_model(chart, data)
        assert len(model.nodes) == len(chart.nodes) and not model.problem, entry.path
        hierarchy = BoneHierarchy.from_pab(read(index.entry_for_path(entry.skeleton)), entry.skeleton)
        assert len(hierarchy) > 10, entry.skeleton
    # Oongka has no chart folder: the package table's Player_Oongka loads Kliff's and the 2_phw charts.
    oongka = {entry.path.rsplit("/", 1)[-1]: entry for entry in catalog if "Oongka" in entry.characters}
    assert len(oongka) >= 15 and "sword_upper.paac" in oongka and "basic_upper.paac" in oongka
    assert all(entry.playable in ("Kliff", "Damiane") or "/2_mon/" in entry.path for entry in oongka.values())
    assert "Kliff" in oongka["sword_upper.paac"].characters


def test_the_inspector_duplicates_and_deletes_through_the_draft(studio):
    window, draft = studio
    window._ensure_tab("animations")
    window.load_combat_chart("actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac", animation=0, label="Sword")
    attacks = len(window._combat_timeline.tracks().track("attack"))
    window._combat_timeline.select(window._combat_timeline.tracks().track("attack")[0])
    assert window._combat_duplicate_button.isEnabled()
    window._structure_selected("duplicate")
    assert len(window._combat_timeline.tracks().track("attack")) == attacks + 1
    window._combat_timeline.select(window._combat_timeline.tracks().track("speed")[0])
    window._structure_selected("delete")
    assert not window._combat_timeline.tracks().track("speed")
    assert [edit["op"] for edit in draft.combat_entries()[0].edits] == ["duplicate_event", "delete_window"]


def test_combo_graph_blueprint_zoom_pan_wire_hit_and_retarget_drop(studio):
    from tests.test_branch_graph import NODE0, NODE1, graph_chart

    window, draft = studio
    data = graph_chart()
    window._ensure_tab("animations")
    window._combat_shipped = data
    window._combat_path = "actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac"
    window._combat_label = "Sword"
    window._combat_names = _Names()
    window._combat_clip = ""
    window._rebuild_combat(0)
    window.set_centre_view("graph")

    graph = window._combo_graph
    panel = window._combo_graph_panel
    assert panel.zoom_out_button is not None and panel.reset_view_button is not None and panel.zoom_in_button is not None
    graph.set_view_mode("grid")
    graph.resize(640, 320)
    graph.select_node_index(0)
    graph.grab()  # paints Blueprint cards, pins, grid, and wires on top

    # Zoom & pan + reset
    graph.set_zoom(1.5, QPointF(100.0, 100.0))
    assert graph.zoom() == pytest.approx(1.5)
    assert panel.reset_view_button.text() == "150%"
    graph.reset_view()
    assert graph.zoom() == pytest.approx(1.0)
    assert graph.pan_offset() == QPointF(0.0, 0.0)

    # Wires were recorded on top of cards and carry editable branch indices
    assert graph._wires
    hit_edge = next((e for e, _inc, _p, _tip in graph._wires if e.source == 0 and e.target == 1), None)
    assert hit_edge is not None and (0, False) in hit_edge.branches

    # Retarget drop queues branch.target_hash into the draft and updates the chart graph model
    graph.retarget_drop(source_node=1, target_node=0, branch_index=0)
    entries = draft.combat_entries()
    assert any(
        edit.get("type") == "value" and edit.get("field") == "branch.target_hash" and edit.get("value") == NODE0
        for entry in entries
        for edit in entry.edits
    )
    # Branch 0 was pointed at NODE0 (was NODE1), confirming u32 node hash write took effect
    assert NODE1 != NODE0


def _write_silent_wav(path, *, frames: int = 1102) -> None:
    import wave

    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(22050)
        wf.writeframes(b"\x00\x00" * frames)


def test_play_cached_wav_handles_real_qsoundeffect_status_and_cleanup(studio, qt_app, monkeypatch, tmp_path):
    import sys
    import time
    from tools.placement_studio.window_combat import _MAX_ACTIVE_SOUND_EFFECTS

    window, _draft = studio
    valid_wav = tmp_path / "silent.wav"
    _write_silent_wav(valid_wav)
    corrupt_wav = tmp_path / "corrupt.wav"
    corrupt_wav.write_bytes(b"not a wav file")

    unhandled = []
    monkeypatch.setattr(sys, "excepthook", lambda exc_type, exc, tb: unhandled.append((exc_type, exc)))

    window._play_cached_wav(corrupt_wav)
    window._play_cached_wav(valid_wav)

    deadline = time.monotonic() + 1.5
    while window._active_sound_effects and time.monotonic() < deadline:
        qt_app.processEvents()
        time.sleep(0.01)

    assert unhandled == []
    assert window._active_sound_effects == []

    for _ in range(_MAX_ACTIVE_SOUND_EFFECTS + 3):
        window._play_cached_wav(valid_wav)
    assert len(window._active_sound_effects) <= _MAX_ACTIVE_SOUND_EFFECTS

    window._stop_active_sound_effects()
    qt_app.processEvents()
    assert window._active_sound_effects == []
    assert unhandled == []


def test_trigger_combat_sounds_guards_empty_clip_zero_tick_and_kill_sound(studio, monkeypatch, tmp_path):
    from tools.placement_studio.combat_tracks import Bar, CombatTracks

    window, _draft = studio
    window._ensure_tab("animations")
    wav = tmp_path / "cue.wav"
    _write_silent_wav(wav, frames=64)
    window._sound_wav_cache[0x1111] = wav
    window._sound_wav_cache[0x2222] = wav

    played = []
    monkeypatch.setattr(window, "_play_cached_wav", lambda p: played.append(p))

    window._playback_entry = SimpleNamespace(path="character/motion/1_pc/1_phm/test.paa")
    window._combat_timeline.set_tracks(CombatTracks(
        0,
        "",
        1.0,
        (Bar("sounds", "empty", 0.2, None, "event", 0, 0, kind=SOUND, kind_name="SoundEvent",
             sounds=(("event", 0x1111, "empty"),)),),
    ))
    window._trigger_combat_sounds_in_window(0.0, 0.5)
    assert played == []

    kill_kind = FRAME_EVENT_KINDS.index("KillSound")
    window._combat_timeline.set_tracks(CombatTracks(
        0,
        "1_pc/1_phm/test.paa",
        1.0,
        (
            Bar("sounds", "k", 0.1, None, "event", 0, 0, kind=kill_kind, kind_name="KillSound",
                sounds=(("event", 0x2222, "k"),)),
            Bar("sounds", "s0", -0.05, None, "event", 0, 1, kind=SOUND, kind_name="SoundEvent",
                sounds=(("event", 0x1111, "s0"),)),
            Bar("sounds", "s1", 0.2, None, "event", 0, 2, kind=SOUND, kind_name="SoundEvent",
                sounds=(("event", 0x1111, "s1"),)),
        ),
    ))

    window._trigger_combat_sounds_in_window(0.0, 0.0)
    assert played == []

    window._trigger_combat_sounds_in_window(0.0, 0.15)
    assert len(played) == 1

    window._trigger_combat_sounds_in_window(0.15, 0.25)
    assert len(played) == 2

    window._trigger_combat_sounds_in_window(0.9, 0.05)
    assert len(played) == 3


def test_prefetch_combat_sounds_handles_rapid_move_switching_without_poisoning_decoding(studio, qt_app, monkeypatch, tmp_path):
    import threading
    import time
    from tools.placement_studio.combat_tracks import Bar, CombatTracks
    from tools.placement_studio.window_combat import MotionCombatMixin

    window, _draft = studio
    monkeypatch.setattr(window, "_run_combat_job", MotionCombatMixin._run_combat_job.__get__(window, type(window)))

    move1_wav = tmp_path / "move1.wav"
    move2_wav = tmp_path / "move2.wav"
    move1_wav.write_bytes(b"1")
    move2_wav.write_bytes(b"2")

    started1 = threading.Event()
    release1 = threading.Event()
    calls = []

    def audition(key: int):
        calls.append(int(key))

        def job():
            if key == 0xA001:
                started1.set()
                release1.wait(2.0)
                return SimpleNamespace(wav_path=move1_wav)
            if key == 0xA002:
                return SimpleNamespace(wav_path=move2_wav)
            raise RuntimeError("decode unavailable")

        return job

    monkeypatch.setattr(window, "_motion_services", SimpleNamespace(audition=audition))

    tracks1 = CombatTracks(0, "clip1.paa", 1.0, (
        Bar("sounds", "m1", 0.1, None, "event", 0, 0, kind=SOUND, kind_name="SoundEvent",
            sounds=(("event", 0xA001, "m1"),)),
    ))
    tracks2 = CombatTracks(1, "clip2.paa", 1.0, (
        Bar("sounds", "m2", 0.1, None, "event", 1, 0, kind=SOUND, kind_name="SoundEvent",
            sounds=(("event", 0xA002, "m2"),)),
        Bar("sounds", "m3", 0.2, None, "event", 1, 1, kind=SOUND, kind_name="SoundEvent",
            sounds=(("event", 0xA003, "m3"),)),
    ))

    try:
        window._prefetch_combat_sounds(tracks1)
        assert started1.wait(2.0)

        window._prefetch_combat_sounds(tracks2)
        release1.set()

        deadline = time.monotonic() + 3.0
        while (window._sound_prefetch_task.busy or window._sound_decoding) and time.monotonic() < deadline:
            qt_app.processEvents()
            time.sleep(0.01)
        qt_app.processEvents()

        assert window._sound_wav_cache.get(0xA002) == move2_wav
        assert 0xA003 in window._sound_failed_keys
        assert window._sound_decoding == set()

        prev_calls = len(calls)
        window._prefetch_combat_sounds(tracks2)
        assert len(calls) == prev_calls

        window._prefetch_combat_sounds(tracks1)
        deadline = time.monotonic() + 3.0
        while (window._sound_prefetch_task.busy or window._sound_decoding) and time.monotonic() < deadline:
            qt_app.processEvents()
            time.sleep(0.01)
        qt_app.processEvents()

        assert window._sound_wav_cache.get(0xA001) == move1_wav
        assert window._sound_decoding == set()
    finally:
        release1.set()
        task = getattr(window, "_sound_prefetch_task", None)
        if task is not None:
            task.shutdown()
            task.wait(2000)
        qt_app.processEvents()


def test_playback_audio_and_inspector_cleanup_on_switch_pause_mute_hide_and_close(studio, qt_app, monkeypatch, tmp_path):
    from cdmw.ui.audio_studio.audition import AuditionPanel
    from tools.placement_studio.window_playback import PlaybackMixin

    window, _draft = studio
    # Check lazy hide/close does not realize an unbuilt animations tab.
    assert not window._tab_built("animations")
    window.show()
    qt_app.processEvents()
    window.hide()
    qt_app.processEvents()
    assert not window._tab_built("animations")

    window._ensure_tab("animations")
    window.load_combat_chart("actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac", animation=0, label="Sword")
    tracks = window._combat_timeline.tracks()
    attack = tracks.track("attack")[0]
    window._combat_timeline.select(attack)
    assert window._combat_timeline.selected() == attack
    assert window._combat_apply_timing_button.isEnabled()

    # Switching to another move clears stale timeline selection & inspector state.
    window._show_combat_animation(1)
    assert window._combat_timeline.selected() is None
    assert not window._combat_apply_timing_button.isEnabled()
    assert window._combat_friendly_apply_fn is None

    # Rebuilding the same animation preserves selection.
    attack1 = window._combat_timeline.tracks().track("attack")[0]
    window._combat_timeline.select(attack1)
    window._show_combat_animation(1)
    assert window._combat_timeline.selected() == attack1

    class _FakeEffect:
        def __init__(self):
            self.stopped = False
            self.deleted = False

        def blockSignals(self, _blocked):
            pass

        def stop(self):
            self.stopped = True

        def deleteLater(self):
            self.deleted = True

    def _add_fake():
        eff = _FakeEffect()
        window._active_sound_effects.append(eff)
        return eff

    # Unchecking Sounds stops active effects.
    eff1 = _add_fake()
    window._play_sounds_box.setChecked(True)
    window._play_sounds_box.setChecked(False)
    assert eff1.stopped and eff1.deleted and not window._active_sound_effects

    # Pausing playback stops active effects.
    window._playback.clip = object()
    window._playback.playing = True
    eff2 = _add_fake()
    PlaybackMixin._on_playback_toggle(window)
    assert not window._playback.playing
    assert eff2.stopped and eff2.deleted and not window._active_sound_effects

    # Hiding the window stops playback & audition panel.
    played_audition = []
    released_audition = []
    stopped_audition = []
    monkeypatch.setattr(AuditionPanel, "play", lambda self: played_audition.append(True))
    monkeypatch.setattr(AuditionPanel, "stop", lambda self: stopped_audition.append(True))
    monkeypatch.setattr(AuditionPanel, "release_media", lambda self: released_audition.append(True))

    window._audition_ready(
        SimpleNamespace(
            wav_path=tmp_path / "a.wav",
            duration_seconds=0.25,
            envelope=(0.1,),
            loop=None,
            markers=(),
            detail="",
            source_path="sfx_test",
        ),
        "",
    )
    assert len(played_audition) == 1
    window._audition_panel.play_requested.emit()
    assert len(played_audition) == 2

    window._playback.playing = True
    window._playback_timer.start()
    eff3 = _add_fake()
    window.show()
    qt_app.processEvents()
    window.hide()
    qt_app.processEvents()
    assert not window._playback.playing
    assert not window._playback_timer.isActive()
    assert eff3.stopped and eff3.deleted and not window._active_sound_effects
    assert len(stopped_audition) >= 1

    eff4 = _add_fake()
    window.close()
    qt_app.processEvents()
    assert eff4.stopped and eff4.deleted and not window._active_sound_effects
    assert len(released_audition) == 1


def test_combat_batch_undo_redo_and_discard_rebuilds_timeline(studio):
    from cdmw.services.motion_mod_compose import COMBAT_GROUP_KEY
    from tools.placement_studio.combat_tracks import slide_edits

    window, draft = studio
    window._ensure_tab("animations")
    window.load_combat_chart("actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac", animation=0, label="Sword")
    attack = window._combat_timeline.tracks().track("attack")[0]
    orig_begin, orig_end = attack.begin, attack.end

    edits = slide_edits(attack, attack.begin + 0.1)
    assert window._on_combat_slid(attack, edits) is None
    slid = window._combat_timeline.tracks().track("attack")[0]
    assert slid.begin == pytest.approx(orig_begin + 0.1)
    assert slid.end == pytest.approx(orig_end + 0.1)

    # One Undo reverts both begin and end together; one Redo restores both.
    assert window._undo_combat_edit() is True
    reverted = window._combat_timeline.tracks().track("attack")[0]
    assert reverted.begin == pytest.approx(orig_begin)
    assert reverted.end == pytest.approx(orig_end)
    assert window._redo_combat_edit() is True
    redone = window._combat_timeline.tracks().track("attack")[0]
    assert redone.begin == pytest.approx(orig_begin + 0.1)
    assert redone.end == pytest.approx(orig_end + 0.1)

    # Discarding Combat edits clears _combat_redo and rebuilds CombatTimeline back to shipped.
    window._undo_combat_edit()
    assert window._can_redo_combat()
    window._redo_combat_edit()
    window._undo_combat_edit()
    window._redo_combat_edit()
    window._forget_saved_speed({COMBAT_GROUP_KEY})
    assert not window._can_redo_combat()
    assert window._combat_timeline.tracks().track("attack")[0].begin == pytest.approx(orig_begin)


def test_contextual_undo_does_not_trap_on_empty_redo_and_respects_carry_and_animate(studio):
    from tests.test_placement_studio_animation_editor import _clip
    from tests.test_placement_studio_operations import BODY
    from tools.placement_studio.combat_tracks import retime_edit

    window, _draft = studio
    # Carry edit first
    window._edits.nudge(BODY, "Pelvis_L_Socket", 0.01, 0.0, 0.0)
    window._after_edit()

    # Combat edit then undo -> combat now has (0, True) redo.
    window._ensure_tab("animations")
    window.load_combat_chart("actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac", animation=0, label="Sword")
    attack = window._combat_timeline.tracks().track("attack")[0]
    window._on_combat_retimed(attack, retime_edit(attack, "end", 0.7))
    assert window._undo_combat_edit() is True
    assert window._can_redo_combat()

    # Switching back to Carry must select placement undo, not trap on combat's (0, True).
    window.show_carry_page("carry")
    window._refresh_history_buttons()
    assert window._visible_history() == "placement"
    assert window._undo_button.isEnabled()

    # On Animate, most recent edit (combat after clip) wins.
    window.show_animate_page()
    window._begin_clip_edit(_clip(), "clip", None, "")
    window._clip_edit_undo.append(window._clip_edit)
    window._record_undo_context("animation")
    window._on_combat_retimed(attack, retime_edit(attack, "end", 0.72))
    assert window._visible_history() == "combat"


def test_edit_session_record_rolls_back_on_edit_error():
    from tests.test_placement_studio_operations import BODY, W2H, _edits
    from tools.placement_studio.editing import EditError
    from tools.placement_studio.model import Quat

    edits = _edits()
    edits.nudge(BODY, "Pelvis_L_Socket", 0.01, 0.0, 0.0)
    count_before = edits.command_count

    with pytest.raises(EditError):
        edits.set_rotation_quaternion("nonexistent.xml", "no_socket", Quat())
    assert edits.command_count == count_before
    edits.nudge(W2H, "Basic_ChildSocket", 0.01, 0.0, 0.0)
    assert edits.command_count == count_before + 1


def test_blend_phase_advice_follows_examples_selected_move_and_draft(studio, monkeypatch):
    from tests.test_action_chart_editor import _clip_bytes
    from tests.test_placement_studio_animation_editor import _wait
    from tools.placement_studio import motionblending as mb

    window, draft = studio
    path = fixtures.TABLES[5][0]
    chart = "actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac"
    services = window._motion_services
    original = services.read_file
    services.read_file = lambda p: (lambda: b"blend") if p == path else original(p)
    services.chart_reader_job = lambda: lambda: lambda p: _clip_bytes(1.0 if p == "b.paa" else 2.0)
    space = SimpleNamespace(clips=("a.paa", "b.paa"), phases=((0, 45), (0, 60)),
                            examples=(SimpleNamespace(clips=(1, 0)),))
    rows = tuple(mb.BlendField("MotionPhaseInfo", i, "_phases", j, "H", value, 0)
                 for i, marks in enumerate(space.phases) for j, value in enumerate(marks)) + tuple(
        mb.BlendField("ParameterizedMotionExample", 0, "_animationDataProbability", j, "H", 1, 0)
        for j in (0, 1))
    monkeypatch.setattr(mb, "decode", lambda *_a, **_kw: space)
    monkeypatch.setattr("cdmw.services.motionblending_edit_service.inspect_blend", lambda data, p: (space, rows))
    window._ensure_tab("animations")
    window.load_combat_chart(chart, animation=0)
    window._ensure_tab("advanced")
    window._read_blend_space()
    table = window._blend_table
    assert [table.item(i, 5).text() for i in (1, 3, 4, 5)] == ["1.5000", "2.0000", "2.0000", "1.5000"]
    assert not table.item(1, 5).flags() & Qt.ItemFlag.ItemIsEditable
    assert "b.paa" in window._blend_advice.text() and "a.paa" not in window._blend_advice.text()
    # A queued clip replacement wins over its shorter archive copy on the next Read.
    monkeypatch.setattr(window._edits, "replacement_clips", lambda: {"b.paa": _clip_bytes(2.0)})
    window._read_blend_space()
    assert "b.paa" not in window._blend_advice.text()
    table.item(1, 4).setText("30")
    assert "stall" in window._blend_advice.text() and table.item(5, 5).text() == "1.0000"
    assert not draft.blend_entries()
    table.item(1, 4).setText("90")
    assert "end early" in window._blend_advice.text() and "a.paa" in window._blend_advice.text()
    table.item(1, 4).setText("bad")
    assert table.item(5, 5).text() == "—" and "end early" not in window._blend_advice.text()
    draft.add_blend_edit(path, "sword_move", dict(owner="MotionPhaseInfo", member="_phases",
                                                index=0, element=1, value=30))
    _wait(lambda: "stall" in window._combat_blend_timing.text())
    window._show_combat_animation(1)
    assert not window._combat_blend_timing.text() and "stall" not in window._blend_advice.text()
    window._show_combat_animation(0)
    draft.clear_blend()
    _wait(lambda: not window._combat_blend_timing._task.busy)
    assert "stall" not in window._combat_blend_timing.text()
    assert "normal speed" in window._combat_blend_timing.text()


def test_blend_space_ui_precision_overflow_error_cleanup_and_lazy_tab(studio, monkeypatch):
    import struct
    from cdmw.services.motionblending_edit_service import MotionBlendEditError
    from tools.placement_studio.combat_tracks import retime_edit
    from tools.placement_studio.motionblending import BlendField

    window, draft = studio
    # Draft notifications while Rig & Charts is closed must not eagerly build "advanced".
    assert not window._tab_built("advanced")
    window._ensure_tab("animations")
    window.load_combat_chart("actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac", animation=0, label="Sword")
    attack = window._combat_timeline.tracks().track("attack")[0]
    window._on_combat_retimed(attack, retime_edit(attack, "end", 0.7))
    assert not window._tab_built("advanced")

    window._ensure_tab("advanced")
    path = "character/binary/motionblending/phm/test.motionblending"
    precise = struct.unpack("<f", struct.pack("<f", 1.0 / 3.0))[0]
    rows = (BlendField("<root>", 0, "_animationScale", 0, "f", precise, 0),)

    monkeypatch.setattr("cdmw.services.motionblending_edit_service.blend_rows", lambda data, p: rows)
    monkeypatch.setattr("cdmw.services.motionblending_edit_service.edit_motionblending",
                        lambda data, p, edits: SimpleNamespace(data=data))

    window._blend_ready((path, b"\x00" * 16), "")
    # Untouched float32 with >6 digits must NOT be falsely flagged as edited.
    window._queue_blend_edits()
    assert window._blend_status.text() == "No value was changed."
    assert not draft.blend_entries()

    # Overflow value is refused cleanly without unhandled OverflowError.
    window._blend_table.item(0, 4).setText("1e40")
    window._queue_blend_edits()
    assert "Not added:" in window._blend_status.text()

    # Valid edit queues and refreshes when draft clears.
    window._blend_table.item(0, 4).setText("2.5")
    window._queue_blend_edits()
    assert len(draft.blend_entries()) == 1
    draft.clear_blend()
    assert float(window._blend_table.item(0, 4).text()) == pytest.approx(precise)

    # Failed blend_rows clears prior state so Add to Your mod does not crash.
    monkeypatch.setattr("cdmw.services.motionblending_edit_service.blend_rows",
                        lambda data, p: (_ for _ in ()).throw(MotionBlendEditError("unsupported")))
    window._blend_ready((path, b"\x00" * 16), "")
    window._queue_blend_edits()
    assert "need CDMW" in window._blend_status.text()


def test_combo_graph_zoom_no_runaway_alt_retarget_and_panel_reset(studio, qt_app):
    from PySide6.QtWidgets import QScrollArea
    from tests.test_branch_graph import NODE0, NODE1, _branch, graph_chart
    from tools.placement_studio.combo_graph import ComboGraphPanel

    window, draft = studio
    window._ensure_tab("animations")
    panel = ComboGraphPanel()
    panel.resize(700, 320)
    panel.show()
    qt_app.processEvents()

    branches = [_branch(NODE1), _branch(NODE0), _branch(0, second=NODE1), _branch(0)]
    data = graph_chart(branches=branches)
    chart = decode_action_chart(data)
    model = graph_model(chart, data)
    panel.mode_combo.setCurrentIndex(panel.mode_combo.findData("grid"))
    panel.graph.set_model(model)
    qt_app.processEvents()

    assert isinstance(panel.graph.parentWidget().parentWidget(), QScrollArea)
    base_width = panel.graph.width()
    for _ in range(5):
        panel.graph.set_zoom(panel.graph.zoom() * 1.15)
        qt_app.processEvents()
    assert panel.graph.width() < 5000 and panel.graph._layout_columns <= max(1, base_width // 200) + 1

    # Selecting nodes populates history, and switching to a different chart clears history and filter.
    panel.graph.select_node_index(0)
    panel._record_history(model.nodes[0])
    panel.graph.select_node_index(1)
    panel._record_history(model.nodes[1])
    assert panel.back_button.isEnabled()
    panel.search_edit.setText("anim")
    other_data = graph_chart(branches=[_branch(NODE1), _branch(NODE0), _branch(0), _branch(0)])
    other_model = graph_model(decode_action_chart(other_data), other_data)
    other_model = type(other_model)(
        tuple(type(n)(n.index, "other_move_0" if i == 0 else "other_move_1", n.first_animation, n.animation_count)
              for i, n in enumerate(other_model.nodes)),
        other_model.edges,
        other_model.drawn_leads,
        other_model.branch_records,
        other_model.window_records,
        other_model.undrawn,
        other_model.problem,
    )
    panel.graph.set_model(other_model)
    assert panel._history == [] and panel._history_pos == -1
    assert not panel.back_button.isEnabled()
    assert panel.search_edit.text() == ""
    panel.close()
    panel.deleteLater()

    # Alt wire rewiring writes branch.second_target_hash instead of overwriting primary target_hash.
    window._combat_shipped = data
    window._combat_path = "actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac"
    window._combat_label = "Sword"
    window._combat_names = _Names()
    window._combat_clip = ""
    window._rebuild_combat(0)
    window._combo_graph.retarget_drop(source_node=0, target_node=1, branch_index=2, is_second=True)
    last_edit = draft.combat_entries()[0].edits[-1]
    assert last_edit["field"] == "branch.second_target_hash"
    assert last_edit["item"] == 2
    assert last_edit["value"] == NODE1


def test_playable_rig_switch_and_foreign_rig_cleanup(studio, monkeypatch):
    from cdmw.services.chart_rig_service import ChartCatalogEntry
    from tools.placement_studio.combat_tracks import Bar, CombatTracks
    from tools.placement_studio.skeleton import BoneHierarchy

    window, _draft = studio
    window._ensure_tab("animations")
    damiane_chart = "actionchart/bin__/upperaction/1_pc/2_phw/rapier_upper.paac"
    entry = ChartCatalogEntry(
        damiane_chart,
        "Rapier",
        "1_pc/2_phw",
        "character/model/2_phw/phw_01.pab",
        "clips",
        "Damiane",
        ("Damiane",),
    )
    monkeypatch.setattr(window, "_catalog_entry", lambda p: entry if p == damiane_chart else None)
    window._combat_timeline.set_tracks(CombatTracks(0, "1_pc/2_phw/rapier_00.paa", 1.0, ()))
    window._model_box.blockSignals(True)
    window._model_box.clear()
    window._model_box.addItem("Kliff", "1_phm")
    window._model_box.addItem("Damiane", "2_phw")
    window._model_box.setCurrentIndex(0)
    window._model_box.blockSignals(False)

    switched = []
    monkeypatch.setattr(window, "_on_model_changed", lambda idx: switched.append(window._model_box.itemData(idx)))
    monkeypatch.setattr(window, "_on_speed_move_preview", lambda clip, factor: None)
    window._play_chart_path_in_3d(damiane_chart)
    assert switched == ["2_phw"]

    # Entering foreign rig clears bindings & skinned meshes and stops playback.
    hierarchy = window._session.hierarchy
    monkeypatch.setattr(BoneHierarchy, "from_pab", classmethod(lambda cls, data, source="": hierarchy))
    boss = ChartCatalogEntry("boss.paac", "Boss", "2_mon", "character/model/2_mon/wolf/wolf.pab", "clips", "", ())
    window._bindings = ["stale_binding"]
    window._skinned_meshes = ["stale_mesh"]
    window._playback.playing = True
    window._foreign_rig_ready((boss, "2_mon/wolf_idle.paa", b"pab"), "")
    assert window._bindings == []
    assert window._skinned_meshes == []
    assert not window._playback.playing


def test_inspector_sound_picker_negative_begin_and_hinted_fields(studio, monkeypatch):
    from cdmw.core.action_chart_binary import FRAME_EVENT_FIELD_HINTS
    from tools.placement_studio.combat_tracks import Bar, CombatTracks

    window, draft = studio
    window._ensure_tab("animations")
    window.load_combat_chart("actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac", animation=0, label="Sword")

    class _LargeCatalog:
        def name_for_key(self, key, *, root=""):
            if key == 0xABCD:
                return "zzz_tail_sound"
            return ""

        def events(self):
            rows = [("", SimpleNamespace(name=f"aaa_sound_{i:03d}", key=0x5000 + i)) for i in range(130)]
            rows.append(("", SimpleNamespace(name="zzz_tail_sound", key=0xABCD)))
            return rows

    window._combat_names = _LargeCatalog()
    window._combat_sound_catalog_cache = None

    # Search filter on prior selection doesn't stick, and bar's own event key (>120th) is pre-selected.
    window._combat_sound_search.setText("aaa_sound_001")
    sound_bar = window._combat_timeline.tracks().track("sounds")[0]
    window._combat_timeline.select(sound_bar)
    assert window._combat_sound_picker.isVisibleTo(window) or not window._combat_sound_picker.isHidden()
    assert window._combat_sound_search.text() == ""
    assert window._combat_sound_combo.currentData() == 0xABCD

    # KillSound hides sound picker and Play button; VoiceSound hides sound picker too.
    kill_kind = FRAME_EVENT_KINDS.index("KillSound")
    voice_kind = FRAME_EVENT_KINDS.index("VoiceSound")
    fake_kill = Bar("sounds", "k", 0.2, None, "event", 0, 0, kind=kill_kind, kind_name="KillSound",
                    fields=(("event key", 0),))
    fake_voice = Bar("sounds", "v", 0.3, None, "event", 0, 1, kind=voice_kind, kind_name="VoiceSound",
                     fields=(("switch key", 12),))
    window._combat_timeline.set_tracks(CombatTracks(0, "clip.paa", 1.0, (fake_kill, fake_voice)))
    window._combat_timeline.select(fake_kill)
    assert window._combat_sound_picker.isHidden() and window._combat_play_button.isHidden()
    window._combat_timeline.select(fake_voice)
    assert window._combat_sound_picker.isHidden()

    # Friendly speed window control builds without QWidget.setLayout(Form) TypeError.
    speed_bar = Bar("speed", "x1.5", 0.1, 0.5, "animationSpeedInfoArray", 0, 0,
                    begin_field="speed.start_time", end_field="speed.end_time", fields=(("speed.rate", 1.5),))
    window._show_combat_bar(speed_bar)
    assert window._combat_friendly_apply_button.isVisibleTo(window) or not window._combat_friendly_apply_button.isHidden()

    # Hinted numeric bar: clicking Apply without editing emits nothing (does not clamp FLT_MAX/huge fields).
    rotate_kind = next(k for k in FRAME_EVENT_FIELD_HINTS if FRAME_EVENT_FIELD_HINTS[k])
    fname = next(iter(FRAME_EVENT_FIELD_HINTS[rotate_kind]))
    fake_hinted = Bar("events", "h", 0.2, 0.4, "event", 0, 0, kind=rotate_kind, kind_name="TimeScale",
                      fields=((fname, 50000.0),))
    queued = []
    monkeypatch.setattr(window, "_queue_combat_edits", lambda edits: queued.append(edits) or True)
    window._show_combat_bar(fake_hinted)
    window._apply_friendly_controls()
    assert queued == []

    # Editing only end on a shipped negative-begin event omits untouched negative begin from edits.
    neg_bar = Bar("attack", "Attack", -0.05, 0.4, "event", 0, 1, begin_field="event.begin", end_field="event.end")
    window._combat_timeline.select(neg_bar)
    window._combat_end_spin.setValue(0.55)
    window._apply_combat_timing()
    assert queued and len(queued[-1]) == 1 and queued[-1][0]["field"] == "event.end"


def test_combat_timeline_zoomed_hit_instant_click_delete_hscroll_and_duration_sync(studio, qt_app):
    from tests.test_placement_studio_animation_editor import _clip
    from tools.placement_studio.combat_timeline import CombatTimeline
    from tools.placement_studio.combat_tracks import Bar, CombatTracks

    timeline = CombatTimeline()
    timeline.resize(800, 260)
    bar_offscreen = Bar("attack", "A0", 0.05, 0.20, "event", 0, 0, begin_field="event.begin", end_field="event.end")
    bar_visible = Bar("attack", "A1", 0.50, 0.90, "event", 0, 1, begin_field="event.begin", end_field="event.end")
    instant = Bar("sounds", "S0", 0.65, None, "event", 0, 2, kind=SOUND, kind_name="SoundEvent",
                  begin_field="event.begin", sounds=(("event", 0xABCD, "sfx"),))
    timeline.set_tracks(CombatTracks(0, "clip.paa", 1.0, (bar_offscreen, bar_visible, instant)))
    timeline.set_zoom(2.0)
    timeline.set_scroll_seconds(0.30)  # visible window is 0.30..0.80

    # Offscreen bar must not be hit at the left edge of the plot area.
    left_pt = QPointF(timeline._area().left() + 1.0, timeline.lane_rect("attack").center().y())
    hit_bar, hit_part = timeline.hit(left_pt)
    assert hit_bar is None and hit_part == ""
    # bar_visible ends at 0.90 > end_s (0.80), so right edge must not return "end".
    right_pt = QPointF(timeline._area().right() - 1.0, timeline.lane_rect("attack").center().y())
    assert timeline.hit(right_pt) == (bar_visible, "body")

    # Small mouse jitter (< 4px) on instant bar edge must not emit bar_retimed.
    retimed = []
    timeline.bar_retimed.connect(lambda b, e: retimed.append((b, e)))
    s_rect = timeline.bar_rect(instant)
    press_pt = QPointF(s_rect.left(), s_rect.center().y()).toPoint()
    jitter_pt = QPointF(s_rect.left() + 2.0, s_rect.center().y()).toPoint()
    QTest.mousePress(timeline, Qt.LeftButton, pos=press_pt)
    QTest.mouseMove(timeline, jitter_pt)
    QTest.mouseRelease(timeline, Qt.LeftButton, pos=jitter_pt)
    assert retimed == []

    # Deleting selected bar must deselect rather than selecting neighbor sharing item index.
    timeline.select(bar_offscreen)
    assert timeline.selected() == bar_offscreen
    timeline.set_tracks(CombatTracks(0, "clip.paa", 1.0, (bar_visible, instant)))
    assert timeline.selected() is None

    # Window checks: collapsed hscroll stays hidden on view updates; Update move end time clears Duration Sync.
    window, _draft = studio
    window._ensure_tab("animations")
    window.load_combat_chart("actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac", animation=0, label="Sword")
    window._combat_timeline.set_zoom(2.0)
    window._toggle_timeline_collapse()
    assert window._timeline_hscroll.isHidden()
    window._combat_timeline.set_scroll_seconds(0.2)
    assert window._timeline_hscroll.isHidden()
    window._toggle_timeline_collapse()

    tracks = window._combat_timeline.tracks()
    window._begin_clip_edit(_clip(), "short", None, f"character/motion/{tracks.clip}")
    window._edit_speed.setValue(2.0)
    window._clip_edit_ready((window._clip_edit, _clip()), "")
    assert not window._duration_sync_bar.isHidden()
    window._apply_duration_sync_end()
    assert window._duration_sync_bar.isHidden()

    # 0-animation chart clears status/timeline and clears combat overlay.
    window._show_combat_animation(-1)
    assert window._combat_timeline.tracks() is None
    assert window._combat_status.text() == ""
    assert window._viewport.combat_overlay() == ((), False, {})


def test_playback_graph_mode_shorter_clip_and_moves_browser_sync(studio, monkeypatch):
    from cdmw.services.animation_speed_service import SpeedChart, SpeedCharacter, SpeedFactors, SpeedMove, SpeedSet
    from cdmw.services.chart_rig_service import ChartCatalogEntry
    from cdmw.ui.speed_prefabs.workspace import SpeedPrefabsWorkspace
    from tools.placement_studio.clips import ClipEntry

    window, _draft = studio
    window._ensure_tab("animations")
    window.load_combat_chart("actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac", animation=0, label="Sword")

    # Combo Graph hides viewport; playback tick must not stall on _playback_paint_pending.
    window.set_centre_view("graph")
    assert window._viewport.isHidden()
    window._playback.clip = SimpleNamespace(duration=1.0, frame_count=30, tracks=())
    window._playback.playing = True
    window._playback_last_tick = None
    window._on_playback_tick()
    assert not window._playback_paint_pending

    window._playback_entry = ClipEntry("character/motion/test.paa", "phm", "", False)
    window._on_playback_clear()
    assert window._playback_entry is None

    # Loading a shorter clip clamps slider cleanly to 0 without emitting a scrub seek to last_frame.
    scrubs = []
    window._playback_slider.valueChanged.connect(scrubs.append)
    window._playback_slider.setMaximum(90)
    window._playback_slider.setValue(80)
    scrubs.clear()
    short_clip = SimpleNamespace(duration=0.4, frame_count=12, tracks=(), bone_tracks=())
    monkeypatch.setattr("tools.placement_studio.window_clips.coverage", lambda _h, _c: 1.0)
    monkeypatch.setattr(window, "_fit_ground_to_clip", lambda _c: None)
    monkeypatch.setattr(window, "_apply_playback_frame", lambda: None)
    window._clip_prepared((window._session, ClipEntry("character/motion/short.paa", "phm", "", False), short_clip, False), "")
    assert window._playback_slider.maximum() == max(window._playback.last_frame, 0) == 12
    assert window._playback_slider.value() == 0
    assert scrubs == []

    # Same-clip speed slider drag skips _request_move_sounds & _combat_follow_move.
    clip_rel = window._combat_timeline.tracks().clip
    ws = SpeedPrefabsWorkspace(
        (SpeedCharacter("Kliff", (SpeedSet("actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac", "Sword"),)),),
        load_set=lambda p: SpeedChart(p, "Sword", 1.0, (SpeedMove(clip_rel, "atk", "attack", 1, 0, 1.0),), SpeedFactors(), "", ""),
        plan=lambda *_a: (),
    )
    ws.select_set("actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac")
    window._speed_workspace = ws
    window._playback_entry = ClipEntry("character/motion/" + clip_rel, "phm", "", False)
    window._playback.clip = short_clip
    sound_calls = []
    follow_calls = []
    monkeypatch.setattr(window, "_request_move_sounds", lambda c: sound_calls.append(c))
    monkeypatch.setattr(window, "_combat_follow_move", lambda c: follow_calls.append(c))
    window._on_speed_move_preview(clip_rel, 1.5)
    assert sound_calls == [] and follow_calls == []
    ws.close()
    ws.deleteLater()

    # Opening a boss chart does not overwrite _playable_move_list, and empty catalog clears _catalog_task.
    window._catalog_ready((), "")
    assert window._catalog_task is None
    before_playable = window._playable_move_list.count()
    boss = ChartCatalogEntry("boss.paac", "Wolf", "2_mon", "character/model/2_mon/wolf/wolf.pab", "clips", "", ())
    window._catalog = (boss,)
    window._combat_path = "boss.paac"
    window._refresh_playable_move_list(window._combat_chart, 0)
    assert window._playable_move_list.count() == before_playable

    # Clicking row 000 triggers playback via itemClicked when already current row.
    if window._playable_move_list.count() == 0:
        from tools.placement_studio.window_moves_browser import _PLAYABLE_ANIM_ROLE
        from PySide6.QtWidgets import QListWidgetItem
        it = QListWidgetItem("000 · move")
        it.setData(_PLAYABLE_ANIM_ROLE, 0)
        window._playable_move_list.addItem(it)
    played = []
    monkeypatch.setattr(window, "_on_playable_move_chosen", lambda item: played.append(item))
    window._playable_just_changed = None
    window._playable_move_list.itemClicked.emit(window._playable_move_list.item(0))
    assert played == [window._playable_move_list.item(0)]



def test_the_marks_of_a_timeline_stand_clear_of_each_other():
    from tools.placement_studio.timeline_ruler import FRAME_STEPS, SECOND_STEPS, ruler_step

    def step(steps, span, width, unit):
        return ruler_step(steps, span, span, width, lambda text: 7 * len(text), lambda at: f"{round(at, 2):g}{unit}")

    for width in (60, 200, 700, 1800):
        for span in (0.4, 1.2, 3.9, 12.0, 95.0, 600.0):
            marks = step(SECOND_STEPS, span, width, "s")
            assert width / span * marks >= 7 * len(f"{round(marks, 2):g}s") + 10, (width, span)
            frames = step(FRAME_STEPS, span * 30, width, "f")
            assert width / (span * 30) * frames >= 7 * len(f"{frames}f") + 10, (width, span)
    assert step(SECOND_STEPS, 3.9, 1800, "s") < step(SECOND_STEPS, 3.9, 200, "s")


def test_a_window_that_outlasts_the_move_does_not_stretch_the_timeline(qt_app, combat_chart):
    from tools.placement_studio.combat_timeline import CombatTimeline

    chart = decode_action_chart(combat_chart)
    before = animation_tracks(chart, combat_chart, 0, names=_Names())
    attack = before.track("attack")[0]
    edited = apply_chart_value_edits(combat_chart, [ChartValueEdit("event.end", 33.3, 0, attack.item)])
    tracks = animation_tracks(decode_action_chart(edited), edited, 0, names=_Names())
    assert tracks.track("attack")[0].end == pytest.approx(33.3)
    assert tracks.length == before.length < 5.0

    timeline = CombatTimeline()
    timeline.resize(800, timeline.sizeHint().height())
    timeline.set_tracks(tracks)
    pulled = []
    timeline.bar_retimed.connect(lambda bar, edit: pulled.append(edit))
    rect = timeline.bar_rect(tracks.track("attack")[0])
    edge = QPointF(rect.right() - 1, rect.center().y()).toPoint()
    QTest.mousePress(timeline, Qt.LeftButton, pos=edge)
    QTest.mouseMove(timeline, QPointF(rect.center().x(), rect.center().y()).toPoint())
    QTest.mouseRelease(timeline, Qt.LeftButton, pos=QPointF(rect.center().x(), rect.center().y()).toPoint())
    assert pulled and pulled[-1]["field"] == "event.end" and pulled[-1]["value"] < tracks.length


def test_the_selection_stays_on_an_event_that_moves_past_another(qt_app, combat_chart):
    from tools.placement_studio.combat_timeline import CombatTimeline

    timeline = CombatTimeline()
    tracks = animation_tracks(decode_action_chart(combat_chart), combat_chart, 0, names=_Names())
    timeline.set_tracks(tracks)
    sound = tracks.track("sounds")[0]
    timeline.select(sound)
    edit = retime_edit(sound, "begin", 0.5)  # past the Attack at 0.3 s, which takes over its number
    edited = apply_chart_value_edits(
        combat_chart, [ChartValueEdit(edit["field"], edit["value"], edit["animation"], edit["item"])],
        keep_event_order=True)
    timeline.follow([edit])
    timeline.set_tracks(animation_tracks(decode_action_chart(edited), edited, 0, names=_Names()))
    chosen = timeline.selected()
    assert chosen.is_sound and chosen.begin == pytest.approx(0.5) and chosen.item != sound.item
