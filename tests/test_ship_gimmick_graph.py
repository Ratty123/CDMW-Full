"""The ship-part graph: docking records, gimmick families, hull selectors and the prefab tree.

Rows are owned compact fixtures; prefab files are the JSON stand-ins of
`tests/ship_parts_fixtures.py` (real prefab decoding is covered by the `real_game` sweep).
"""

import struct

import pytest

from cdmw.core.ship_gimmick_graph import (
    DOCK_FIELD,
    DOCK_LIST_FIELD,
    ShipGraphError,
    Transform,
    append_docking_elements,
    docking_bindings,
    docking_element,
    hull_selectors,
    item_gimmick_family,
    pac_companions,
    prefab_file_for,
    rebind_item_gimmicks,
    resolve_ship_part,
    set_hull_selectors,
)
from cdmw.core.item_layout import read_item_layout
from cdmw.domain.ship_parts.catalog import hull, hull_keys
from tests import ship_parts_fixtures as fx


@pytest.fixture
def game(tmp_path, monkeypatch):
    fx.install_fake_prefabs(monkeypatch)
    return fx.Game(tmp_path)


def _row(game, key):
    return game.source().rows("iteminfo.dlc_01")[key]


def test_docking_records_and_the_gimmick_family(game):
    sail, prow = _row(game, fx.SAIL), _row(game, fx.PROW)
    single = docking_bindings(sail)
    assert [(b.field, b.gimmick, b.parent_socket) for b in single] == [(DOCK_FIELD, 1012326, "B_GMK_05")]
    listed = docking_bindings(prow)
    assert [(b.field, b.index, b.gimmick, b.parent_socket) for b in listed] == [
        (DOCK_LIST_FIELD, 0, 1012188, "Bow_00"), (DOCK_LIST_FIELD, 1, 1013602, "Bow_01")]
    assert item_gimmick_family(prow) == (1012188, 1013602)
    assert hull_keys(hull_selectors(prow)) == ("standard",)


def test_rebinding_gimmicks_changes_only_their_words(game):
    prow = _row(game, fx.PROW)
    out = rebind_item_gimmicks(prow, {1012188: 1990001, 1013602: 1990002})
    assert len(out) == len(prow) and item_gimmick_family(out) == (1990001, 1990002)
    assert sum(a != b for a, b in zip(prow, out)) <= 12  # three u32 words
    before, after = read_item_layout(prow), read_item_layout(out)
    assert all(before.data(n) == after.data(n) for n in before.fields
               if n not in ("_gimmickInfo", DOCK_FIELD, DOCK_LIST_FIELD))
    with pytest.raises(ShipGraphError, match="does not bind gimmick 5"):
        rebind_item_gimmicks(prow, {5: 6})


def test_docking_list_grows_and_hulls_widen(game):
    cannon, turtle = _row(game, fx.CANNON), _row(game, fx.TURTLE)
    donor = docking_bindings(cannon)[0]
    grown = append_docking_elements(turtle, [docking_element(cannon, donor)])
    assert [b.parent_socket for b in docking_bindings(grown)] == ["Socket_W", "Socket_A"]
    widened = set_hull_selectors(grown, (*hull_selectors(grown), hull("large").selector))
    assert hull_keys(hull_selectors(widened)) == ("turtleship", "large")
    with pytest.raises(ShipGraphError, match="no docking list"):
        append_docking_elements(_row(game, fx.SAIL), [b"x"])


def test_paths_and_transforms():
    assert prefab_file_for("/object/cd_gimmick/a/b.prefab") == "object/bin__/cd_gimmick/a/b.prefab"
    assert pac_companions(fx.SAIL_PAC) == (fx.SAIL_XML, fx.SAIL_CLOTH, fx.SAIL_HAVOK)
    quarter = Transform(rotation=(0.0, 0.70710678, 0.0, 0.70710678), translation=(1.0, 2.0, 3.0))
    m = quarter.matrix()
    assert m[3] == 1.0 and m[7] == 2.0 and m[11] == 3.0
    assert m[0] == pytest.approx(0.0, abs=1e-6) and m[2] == pytest.approx(1.0) and m[8] == pytest.approx(-1.0)
    assert Transform.from_bytes(struct.pack("<10f", 1, 1, 1, 0, 0, 0, 1, 0, 0, 0)).is_identity
    assert Transform.from_bytes(b"short") is None


def test_resolving_a_multi_gimmick_static_part(game):
    source = game.source()
    gimmicks = source.rows("gimmickinfo.dlc_01")
    graph = resolve_ship_part(_row(game, fx.PROW), slot="ShipFigurehead", gimmick_row=gimmicks.get,
                              read=source.read_or_none, has=source.has)
    assert graph.gimmick_keys == (1012188, 1013602) and graph.pipeline == "static"
    assert graph.docking_form == "list" and graph.sockets == ("Bow_00", "Bow_01")
    root = graph.gimmicks[0].root
    assert root.sidecars == (fx.PROW_PAMI,) and root.meshes == (fx.PROW_PAM,)
    child = root.children[0]
    assert child.value == fx.LAMP_CHILD and child.transform.translation == pytest.approx((0.5, 2.0, -1.0))
    assert graph.missing == ("object/texture/lamp_missing.dds",)
    placements = graph.placements()
    assert [p[0] for p in placements] == [fx.PROW_PAM, fx.PROW_LAMP_PAM]
    assert placements[1][1][3] == pytest.approx(0.5) and placements[1][1][7] == pytest.approx(2.0)
    assert set(graph.sidecars()) == {fx.PROW_PAMI, fx.PROW_LAMP_PAMI}
    assert graph.sidecars(1013602) == (fx.PROW_PAMI,)


def test_resolving_a_rigged_sail_finds_its_companions(game):
    source = game.source()
    graph = resolve_ship_part(_row(game, fx.SAIL), slot="ShipSail", gimmick_row=source.rows("gimmickinfo.dlc_01").get,
                              read=source.read_or_none, has=source.has)
    assert graph.pipeline == "rigged" and graph.docking_form == "single"
    node = graph.gimmicks[0].root
    assert node.meshes == (fx.SAIL_PAC,) and node.sidecars == (fx.SAIL_XML,)
    assert set(node.companions) == {fx.SAIL_CLOTH, fx.SAIL_HAVOK} and node.sockets == ("FX_01_Socket",)
    assert set(graph.files()) >= {fx.SAIL_PAC, fx.SAIL_XML, fx.SAIL_CLOTH}


def test_an_unreadable_child_or_missing_gimmick_is_reported_not_raised(game):
    del game.files["object/bin__/cd_gimmick/00_common/lamp/gimmick_ship_lamp_0001.prefab"]
    source = game.source()
    rows = dict(source.rows("gimmickinfo.dlc_01"))
    rows.pop(1013602)
    graph = resolve_ship_part(_row(game, fx.PROW), slot="ShipFigurehead", gimmick_row=rows.get,
                              read=source.read_or_none, has=source.has)
    assert "object/bin__/cd_gimmick/00_common/lamp/gimmick_ship_lamp_0001.prefab" in graph.missing
    assert any("1013602" in note for note in graph.notes)
    assert [p[0] for p in graph.placements()] == [fx.PROW_PAM]
