"""Create New Item's ship templates: clone requests, the assembled preview and its root-only fallback.

Synthetic game from `tests/ship_parts_fixtures.py`; nothing is written outside `tmp_path`.
"""

import pytest

from cdmw.domain.ship_parts.recipe import MaterialEdit
from cdmw.services import new_item_ship_parts as ship
from cdmw.services import ship_parts_service as service
from tests import ship_parts_fixtures as fx


@pytest.fixture
def game(tmp_path, monkeypatch):
    fx.install_fake_prefabs(monkeypatch)
    return fx.Game(tmp_path / "game")


@pytest.fixture
def catalog(game):
    return service.load_ship_catalog(game.source())


def test_requests_become_clones_and_cross_hull_needs_the_opt_in(game, catalog):
    request = ship.ShipCloneRequest(template=fx.PROW, names={"eng": "Gold Prow"}, hulls=("large",))
    with pytest.raises(ship.ShipTemplateError, match="experimental cross-hull unlock"):
        ship.clone_from_request(request)
    clone = ship.clone_from_request(ship.ShipCloneRequest(
        template=fx.SAIL, names={"eng": "Fast Sail"}, stats=((0, 1000002, 9000),), prices=((1, 50),),
        materials=(MaterialEdit("_tintColorR", "0 0 1", kind="color"),), shops=("Store_Del_Shipitem_01",)))
    assert clone.donor == fx.SAIL and clone.edit.stats[0].value == 9000 and clone.edit.shops == ("Store_Del_Shipitem_01",)
    with pytest.raises(ship.ShipTemplateError, match="English name"):
        ship.clone_from_request(ship.ShipCloneRequest(template=fx.SAIL, names={}))


def test_building_a_ship_clone_plans_the_whole_family(game, catalog):
    plan = ship.build_ship_clone(game.source(), catalog, ship.ShipCloneRequest(
        template=fx.PROW, names={"eng": "Gold Prow"},
        materials=(MaterialEdit("_baseColorTexture", "object/texture/gold.dds", gimmick=1013602),)))
    [record] = plan.clones.values()
    assert record["gimmicks"] == {"1012188": 1990001, "1013602": 1990002}
    # A per-variant edit owns only that variant's material file.
    assert any(path.endswith("cd_gimmick_ship_bowdeco_0001_cdmw1990000.pami") for path in plan.additions)
    with pytest.raises(ship.ShipTemplateError, match="No shipped ShipFigurehead part fits"):
        ship.build_ship_clone(game.source(), catalog, ship.ShipCloneRequest(
            template=fx.PROW, names={"eng": "x"}, hulls=("panokseon",), cross_hull=True))


def test_ship_templates_are_known_by_their_slot(game, catalog):
    class Snapshot:
        def row(self, key):
            from cdmw.core.iteminfo_row import parse_iteminfo_row

            return parse_iteminfo_row(game.source().rows("iteminfo.dlc_01")[key])

        def equip_type_name(self, row):
            return fx.EQUIP.get(row.equip_type_key, "")

    assert ship.is_ship_template(Snapshot(), fx.SAIL) and not ship.is_ship_template(Snapshot(), 1001)
    assert not ship.is_ship_template(Snapshot(), 424242)
    notes = ship.ship_template_notes(catalog.part(fx.SAIL))
    assert any("vertex layout" in note for note in notes) and "DMM 5.2.2" in notes[-1]
    assert any("without its textures" in note for note in notes)


def test_the_assembled_preview_places_children_and_names_missing_textures(game, catalog):
    source = game.source()
    scene = ship.assembled_preview_scene(catalog.part(fx.PROW), source.has)
    assert not scene.root_only and scene.gimmick == 1012188
    assert [(part.mesh, part.root) for part in scene.parts] == [(fx.PROW_PAM, True), (fx.PROW_LAMP_PAM, False)]
    lamp = scene.parts[1]
    assert lamp.matrix[3] == pytest.approx(0.5) and lamp.matrix[7] == pytest.approx(2.0)
    assert lamp.sidecar == fx.PROW_LAMP_PAMI and scene.parts[0].sidecar == fx.PROW_PAMI
    assert scene.missing_textures == ("object/texture/lamp_missing.dds",) and "not in the game's archives" in scene.notes[-1]
    assert scene.selectable()[1][0] == "cd_gimmick_ship_lamp_0001"
    variant = ship.assembled_preview_scene(catalog.part(fx.PROW), source.has, gimmick=1013602)
    assert [part.mesh for part in variant.parts] == [fx.PROW_PAM]
    with pytest.raises(ship.ShipTemplateError, match="not one of this part's variants"):
        ship.assembled_preview_scene(catalog.part(fx.PROW), source.has, gimmick=5)


def test_an_unreadable_child_falls_back_to_the_root(game, catalog):
    source = game.source()
    exists = lambda path: path != fx.PROW_LAMP_PAM and source.has(path)  # noqa: E731
    scene = ship.assembled_preview_scene(catalog.part(fx.PROW), exists)
    assert scene.root_only and [part.mesh for part in scene.parts] == [fx.PROW_PAM]
    assert scene.notes[0].startswith("Showing the root alone") and fx.PROW_LAMP_PAM in scene.notes[0]


def test_sail_preview_and_mesh_handoff(game, catalog):
    source = game.source()
    scene = ship.assembled_preview_scene(catalog.part(fx.SAIL), source.has)
    assert [(part.mesh, part.sidecar) for part in scene.parts] == [(fx.SAIL_PAC, fx.SAIL_XML)]
    mesh, data, sidecar = ship.mesh_handoff(catalog.part(fx.SAIL), fx.SAIL_PAC, source.read_or_none)
    assert data == game.files[fx.SAIL_PAC] and sidecar == fx.SAIL_XML
    with pytest.raises(ship.ShipTemplateError, match="not one of this part's meshes"):
        ship.mesh_handoff(catalog.part(fx.SAIL), fx.PROW_PAM, source.read_or_none)


def test_opening_a_game_folder_builds_the_source_from_archive_entries(game, tmp_path):
    entries = [game.entry(path) for path in game.files]
    reads = []

    def read(entry):
        reads.append(entry.path)
        return game.files[entry.path]

    source, catalog = service.open_ship_catalog(tmp_path, scan=lambda _root: entries, read_entry=read)
    assert [part.item_key for part in catalog.parts] == [fx.SAIL, fx.PROW, fx.CANNON, fx.TURTLE]
    assert "gamedata/stringtable/binary__/eng/item.paloc" in source.item_paloc.values()
    assert fx.SAIL_PAC not in reads  # meshes are not read to list parts
    with pytest.raises(service.ShipPartsError, match="Set the game folder"):
        service.open_ship_catalog(tmp_path / "nowhere")


def _triangle(path, _data):
    from cdmw.modding.mesh_parser import ParsedMesh, SubMesh

    part = SubMesh(name=path, material=path, vertices=[(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)],
                   normals=[(0.0, 0.0, 1.0)] * 3, faces=[(0, 1, 2)])
    return ParsedMesh(path=path, format="pam", submeshes=[part])


def test_the_preview_mesh_places_every_part(game, catalog):
    source = game.source()
    scene = ship.assembled_preview_scene(catalog.part(fx.PROW), source.has)
    mesh, notes = ship.ship_preview_mesh(scene, source.read_or_none, parse=_triangle)
    root, lamp = mesh.submeshes
    assert root.vertices[1] == pytest.approx((1.0, 0.0, 0.0))
    assert lamp.vertices[0] == pytest.approx((0.5, 2.0, -1.0)) and lamp.vertices[1] == pytest.approx((1.5, 2.0, -1.0))
    assert mesh.bbox_max[1] == pytest.approx(3.0) and "not in the game's archives" in notes[-1]

    def broken(path, data):
        if path == fx.PROW_LAMP_PAM:
            raise ValueError("bad mesh")
        return _triangle(path, data)

    mesh, notes = ship.ship_preview_mesh(scene, source.read_or_none, parse=broken)
    assert len(mesh.submeshes) == 1 and any("Left out cd_gimmick_ship_lamp_0001: bad mesh" in note for note in notes)
    with pytest.raises(ship.ShipTemplateError, match="root mesh"):
        ship.ship_preview_mesh(scene, source.read_or_none, parse=lambda p, d: (_ for _ in ()).throw(ValueError("x")))
