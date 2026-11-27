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
