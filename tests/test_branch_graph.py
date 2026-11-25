"""The branch graph: node and set ranges, record kinds, leads, Combo Graph edges, branch windows.

Synthetic charts pin the grammar read from the exe (see "Branch graph" in
`cdmw/core/action_chart_binary.py`); the `real_game` check proves it on every shipped chart.
"""

from __future__ import annotations

import struct

import pytest

from cdmw.core.action_chart_binary import (
    BRANCH_DIRECT,
    BRANCH_EXTERNAL_SET,
    BRANCH_LOCAL_SET,
    BRANCH_STRUCTURE_REFUSAL,
    FLT_MAX,
    LAYOUT_CHART,
    LEAD_EXTERNAL_SET,
    LEAD_NO_TARGET,
    LEAD_OTHER_CHART,
    LEAD_SKIPPED_KIND,
    ActionChartError,
    decode_action_chart,
    decode_branch_graph,
    delete_branch,
    duplicate_branch,
    insert_branch,
)
from tests import test_action_chart_binary as fixtures

NODE0, NODE1, ELSEWHERE, SET_HASH = 0xAAAA0001, 0xBBBB0002, 0xDEAD0003, 0x99990004


def _branch(target: int, second: int = 0, skipped: bool = False) -> bytes:
    row = bytearray(0x38)
    struct.pack_into("<II", row, 0x14, target, second)
    row[0x32] = int(skipped)
    return bytes(row)


def _record(flags: int, index: int = 0, *, start: float = 0.0, end: float = FLT_MAX, set_hash: int = 0) -> bytes:
    row = bytearray(32)
    struct.pack_into("<IffH", row, 0, set_hash, start, end, index)
    struct.pack_into("<I", row, 0x14, 1)
    row[0x1D] = flags
    return bytes(row)


def branch_section(branches, sets, records) -> bytes:
    out = struct.pack("<I", len(branches)) + b"".join(branches)
    out += struct.pack("<I", len(sets)) + b"".join(struct.pack("<HHI", count, first, value) for count, first, value in sets)
    return out + struct.pack("<I", len(records)) + b"".join(records)


#: b0 -> node 1, b1 -> node 0, b2 -> a node of another chart, b3 -> no target.
BRANCHES = [_branch(NODE1), _branch(NODE0), _branch(ELSEWHERE), _branch(0)]
#: s0 = records 0..1, s1 = record 2 (sorted by hash, as the game's binary search needs).
SETS = [(2, 0, 0x1000), (1, 2, 0x2000)]
RECORDS = [
    _record(0x01, 1),                           # 0: s0 member -> b1 -> node 0
    _record(0x01, 2),                           # 1: s0 member -> b2 -> another chart
    _record(0x01, 3),                           # 2: s1 member -> b3 -> no target
    _record(0x01, 0, start=0.2, end=0.6),       # 3: node 0 -> b0 -> node 1, a part-move window
    _record(0x06, 0),                           # 4: node 0 expands local set s0
    _record(0x0A, set_hash=SET_HASH),           # 5: node 0 expands an external set
    _record(0x01, 1),                           # 6: node 1 -> b1 -> node 0
    _record(0x04, 1, start=0.5),                # 7: node 1 -> local set s1 (no expand bit), opens at 0.5 s
]
NODES = ((3, 3, NODE0), (6, 2, NODE1))


def graph_chart(records=RECORDS, nodes=NODES, sets=SETS, branches=BRANCHES) -> bytes:
    return fixtures.chart_bytes(branches=branch_section(branches, sets, records), node_branches=nodes)


def test_records_are_owned_by_node_and_set_ranges_and_classed_by_their_flag():
    data = graph_chart()
    chart = decode_action_chart(data)
    graph = decode_branch_graph(chart, data)
    assert graph.tiles and graph.node_ranges == ((3, 3), (6, 2))
    assert [(r.owner_kind, r.owner) for r in graph.records] == [
        ("set", 0), ("set", 0), ("set", 1), ("node", 0), ("node", 0), ("node", 0), ("node", 1), ("node", 1)]
    assert [r.kind for r in graph.records] == [BRANCH_DIRECT] * 4 + [BRANCH_LOCAL_SET, BRANCH_EXTERNAL_SET,
                                                                     BRANCH_DIRECT, BRANCH_LOCAL_SET]
    assert graph.records[5].set_hash == SET_HASH and graph.records[5].target == -1
    assert graph.node_of_hash(NODE1) == 1 and graph.node_of_hash(ELSEWHERE) == -1 and graph.node_of_hash(0) == -1
    assert not graph.records[3].whole_move and graph.records[4].whole_move


def test_leads_expand_sets_as_the_walker_does():
    data = graph_chart()
    graph = decode_branch_graph(decode_action_chart(data), data)
    node0 = [(lead.record, lead.member, lead.via_set, lead.target_node, lead.reason) for lead in graph.leads(0)]
    assert node0 == [(3, 3, -1, 1, ""), (4, 0, 0, 0, ""), (4, 1, 0, -1, LEAD_OTHER_CHART),
                     (5, 5, -1, -1, LEAD_EXTERNAL_SET)]
    node1 = [(lead.record, lead.member, lead.via_set, lead.target_node, lead.reason) for lead in graph.leads(1)]
    assert node1 == [(6, 6, -1, 0, ""), (7, 2, 1, -1, LEAD_NO_TARGET)]


def test_kinds_the_target_lookup_skips_are_leads_without_a_node():
    records = list(RECORDS)
    records[6] = _record(0x10, 1)  # flag 0x10 (and 0x20): 0x1421c0f10 skips the record
    branches = list(BRANCHES)
    branches[0] = _branch(NODE1, skipped=True)  # byte +0x32 set: the lookup skips the branch
    data = graph_chart(records, branches=branches)
    graph = decode_branch_graph(decode_action_chart(data), data)
    assert [(lead.record, lead.target_node, lead.reason) for lead in graph.leads(1)][0] == (6, -1, LEAD_SKIPPED_KIND)
    assert [(lead.record, lead.target_node, lead.reason) for lead in graph.leads(0)][0] == (3, -1, LEAD_SKIPPED_KIND)


def test_a_branch_second_target_is_a_second_lead():
    branches = list(BRANCHES)
    branches[2] = _branch(ELSEWHERE, second=NODE1)  # +0x18: the lookup compares it too
    branches[1] = _branch(NODE0, second=NODE0)  # the same hash twice is one lead
    data = graph_chart(branches=branches)
    graph = decode_branch_graph(decode_action_chart(data), data)
    via_set = [(lead.member, lead.target_node, lead.second) for lead in graph.leads(0) if lead.record == 4]
    assert via_set == [(0, 0, False), (1, -1, False), (1, 1, True)]


def test_a_set_member_marked_to_expand_is_skipped_inside_a_set():
    records = list(RECORDS)
    records[1] = _record(0x06, 1)  # s0's second member is itself an expand-marked set: the walker skips it
    data = graph_chart(records)
    graph = decode_branch_graph(decode_action_chart(data), data)
    assert [lead.member for lead in graph.leads(0) if lead.record == 4] == [0]


@pytest.mark.parametrize("records, nodes, message", [
    ([*RECORDS[:3], _record(0x01, 9), *RECORDS[4:]], NODES, "names branch 9 of 4"),
    ([*RECORDS[:7], _record(0x04, 5)], NODES, "names branch set 5 of 2"),
    (RECORDS, ((3, 3, NODE0), (6, 3, NODE1)), "node 1 names branch records 6..9 of 8"),
])
def test_out_of_range_indices_are_refused(records, nodes, message):
    data = graph_chart(records, nodes)
    with pytest.raises(ActionChartError, match=message):
        decode_branch_graph(decode_action_chart(data), data)


def test_overlapping_ranges_do_not_tile():
    data = graph_chart(nodes=((3, 3, NODE0), (5, 3, NODE1)))
    assert not decode_branch_graph(decode_action_chart(data), data).tiles


def test_branch_structure_edits_stay_refused():
    for edit in (insert_branch, delete_branch, duplicate_branch):
        with pytest.raises(ActionChartError, match="matches a branch's target"):
            edit(graph_chart())
    assert "cannot be proven safe" in BRANCH_STRUCTURE_REFUSAL


def test_the_combo_graph_draws_edges_inside_the_chart_and_counts_the_rest():
    from tools.placement_studio.combo_graph import graph_model

    data = graph_chart()
    model = graph_model(decode_action_chart(data), data)
    assert [(edge.source, edge.target, edge.records) for edge in model.edges] == [(0, 0, (4,)), (0, 1, (3,)),
                                                                                    (1, 0, (6,))]
    assert dict(model.undrawn_of(0)) == {LEAD_OTHER_CHART: 1, LEAD_EXTERNAL_SET: 1}
    assert dict(model.undrawn_of(1)) == {LEAD_NO_TARGET: 1}
    assert model.note_values() == {"edges": 3, "outside": 2, "skipped": 0, "none": 1}
    assert model.note.startswith("3 branch leads reach nodes of this chart")
    assert [edge.source for edge in model.edges_to(0)] == [1]
    assert "not given" in graph_model(decode_action_chart(data)).note


def test_branch_windows_are_a_read_only_track_of_the_node_that_plays_the_move():
    from tools.placement_studio.combat_tracks import retime_edit, animation_tracks

    data = graph_chart()
    chart = decode_action_chart(data)
    tracks = animation_tracks(chart, data, 0)
    bars = tracks.track("branches")
    assert [(bar.item, bar.begin, bar.end, bar.label) for bar in bars] == [(3, pytest.approx(0.2), pytest.approx(0.6),
                                                                            "→ node 1")]
    assert "1 of node 0's 3 branches" in tracks.notes[0] and "0 open after it ends" in tracks.notes[0]
    with pytest.raises(ValueError, match="cannot be moved"):
        retime_edit(bars[0], "begin", 0.3)
    later = animation_tracks(chart, data, 1).track("branches")
    assert [(bar.item, bar.begin, bar.end, bar.label) for bar in later] == [
        (7, pytest.approx(0.5), pytest.approx(2.5), "→ no target")]  # FLT_MAX ends at the end of the move
    records = list(RECORDS)
    records[3] = _record(0x01, 0, start=2.0, end=9.0)  # opens after the 1.5 s move: counted, not drawn
    late = graph_chart(records)
    tracks = animation_tracks(decode_action_chart(late), late, 0)
    assert not tracks.track("branches") and tracks.length == pytest.approx(1.5)
    assert "1 open after it ends" in tracks.notes[0]


def test_the_timeline_does_not_drag_a_branch_window(qt_app):
    from PySide6.QtCore import QPointF

    from tools.placement_studio.combat_timeline import CombatTimeline
    from tools.placement_studio.combat_tracks import animation_tracks

    data = graph_chart()
    tracks = animation_tracks(decode_action_chart(data), data, 0)
    timeline = CombatTimeline()
    timeline.resize(700, timeline.sizeHint().height())
    timeline.set_tracks(tracks)
    bar = tracks.track("branches")[0]
    rect = timeline.bar_rect(bar)
    assert timeline.hit(QPointF(rect.left(), rect.center().y())) == (bar, "body")
    timeline.grab()


@pytest.fixture
def qt_app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


# --- real_game ---------------------------------------------------------------------------------


@pytest.mark.real_game
def test_every_shipped_chart_reads_its_branch_graph_exactly():
    """558 charts: node and set ranges tile the records, every index is in range, every set list is
    sorted by hash, node hashes are unique, and the totals match the 2026-11-25 probe."""

    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.services.action_chart_edit_service import chart_archive_index
    from tools.placement_studio import corpus

    if not corpus.game_root().is_dir():
        pytest.skip("needs the installed game")
    index = chart_archive_index(corpus.game_root())
    totals = {"charts": 0, "records": 0, "edges": 0, "outside": 0, "skipped": 0, "none": 0}
    kinds = {BRANCH_DIRECT: 0, BRANCH_LOCAL_SET: 0, BRANCH_EXTERNAL_SET: 0}
    for path in sorted(index.paths_by_extension.get(".paac", ())):
        data = read_archive_entry_data(index.entry_for_path(path))[0]
        chart = decode_action_chart(data, virtual_path=path)
        if chart.layout != LAYOUT_CHART:
            continue
        graph = decode_branch_graph(chart, data)
        assert graph.tiles, path
        hashes = [found.hash for found in graph.sets]
        assert hashes == sorted(hashes), path
        assert len(set(graph.node_hashes)) == len(graph.node_hashes), path
        totals["charts"] += 1
        totals["records"] += len(graph.records)
        for record in graph.records:
            kinds[record.kind] += 1
            if record.kind == BRANCH_DIRECT:
                # A kind the target lookup skips names no target, and every other branch record names one.
                special = bool(record.flags & 0x30) or graph.branch_skipped[record.target]
                assert special == (graph.branch_targets[record.target] == 0), (path, record.index)
        for node in range(len(chart.nodes)):
            for lead in graph.leads(node):
                if lead.target_node >= 0:
                    totals["edges"] += 1
                elif lead.reason == LEAD_NO_TARGET:
                    totals["none"] += 1
                elif lead.reason == LEAD_SKIPPED_KIND:
                    totals["skipped"] += 1
                else:
                    totals["outside"] += 1
    # Game 2.05 + dlc_01, 2026-11-25.
    assert totals["charts"] >= 558 and totals["records"] >= 196_774
    assert kinds[BRANCH_DIRECT] >= 157_235 and kinds[BRANCH_LOCAL_SET] >= 4_189 and kinds[BRANCH_EXTERNAL_SET] >= 35_350
    # 146,600 edges (692 of them second targets), 83,643 leads outside the chart (48,293 to nodes,
    # 35,350 through sets), 26,773 of kinds the lookup skips, none to no target.
    assert totals["edges"] >= 146_600 and totals["outside"] >= 83_643 and totals["skipped"] >= 26_773
    assert totals["none"] == 0
