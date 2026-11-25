"""Prefabs & World > Ship Parts (offscreen Qt): filters, overrides, drafts, handoffs and the lazy page.

Synthetic ship game from `tests/ship_parts_fixtures.py`; drafts live under `tmp_path`.
Run apart from the Atmosphere page tests in long Qt runs (see docs/test-matrix.md).
"""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from cdmw.services import new_item_ship_parts as ship
from cdmw.services import ship_parts_service as service
from tests import ship_parts_fixtures as fx
from tests.test_new_item_ship_part_dialog import Viewport


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def game(tmp_path, monkeypatch):
    fx.install_fake_prefabs(monkeypatch)
    return fx.Game(tmp_path / "game")


def _page(game, tmp_path, calls):
    from cdmw.ui.prefabs_world.ship_parts_page import ShipPartsActions, ShipPartsPage

    source = game.source()
    catalog = service.load_ship_catalog(source)
    actions = ShipPartsActions(
        export=lambda recipe: calls.append(("export", recipe)), clone=lambda key: calls.append(("clone", key)),
        open_mesh=lambda part, mesh: calls.append(("mesh", part.item_key, mesh)),
        preview_source=lambda part, gimmick: (lambda stop: ship.assembled_preview_scene(part, source.read_or_none,
                                                                                         gimmick=gimmick)),
        preview_scene=lambda part, gimmick: ship.assembled_preview_scene(part, source.read_or_none, gimmick=gimmick),
        draft_path=tmp_path / "drafts" / "ship_parts_draft.json", viewport_factory=Viewport)
    page = ShipPartsPage(actions)
    page.set_catalog(catalog)
    return page, catalog


def test_filters_preview_and_overrides(app, game, tmp_path):
    calls = []
    page, _catalog = _page(game, tmp_path, calls)
    try:
        assert page.parts.count() == 4 and not page.export_button.isEnabled()
        page.slot.setCurrentIndex(page.slot.findData("ShipFigurehead"))
        assert page.parts.count() == 1 and page.current_key() == fx.PROW
        assert page.subparts.count() == 2 and page._viewport.shown[-1][0] == ("ship", fx.PROW, 0)
        assert "2 gimmick variant(s)" in page.notes.text()
        page.slot.setCurrentIndex(0)
        page.hull.setCurrentIndex(page.hull.findData("small"))
        assert page.current_key() == fx.SAIL
        page.editor.stats.item(0, 2).setText("2500")
        edit = page.recipe.override(fx.SAIL)
        assert edit is not None and edit.stats[0].value == 2500
        assert page.parts.item(0).text().startswith("● ") and page.export_button.isEnabled()
        page.export_button.click()
        assert calls[-1][0] == "export" and calls[-1][1].override(fx.SAIL).stats[0].value == 2500
        page.clone_button.click()
        assert calls[-1] == ("clone", fx.SAIL)
        page.editor.open_mesh_button.click()
        assert calls[-1] == ("mesh", fx.SAIL, fx.SAIL_PAC)
        title, prepare = page._project_recipe()
        document, files = prepare(None, "Fast sails")("c1", "components/c1")
        assert title == "Ship part overrides" and document["ship_recipe"]["title"] == "Fast sails" and files == {}
        page.editor.stats.item(0, 2).setText("x")
        assert "not a whole number" in page.status.text()
        page.editor.stats.item(0, 2).setText(str(page.current_part().stats[0].value))
        assert page.recipe.override(fx.SAIL) is None and not page.export_button.isEnabled()
    finally:
        page.shutdown()
        page.deleteLater()


def test_overrides_are_kept_as_a_draft_and_restored(app, game, tmp_path):
    calls = []
    page, _catalog = _page(game, tmp_path, calls)
    try:
        page.select_part(fx.CANNON)
        page.editor.prices.item(0, 1).setText("777")
        page.flush_draft()
        assert service.load_ship_draft(tmp_path / "drafts" / "ship_parts_draft.json").override(fx.CANNON) is not None
    finally:
        page.shutdown()
        page.deleteLater()
    again, _catalog = _page(game, tmp_path, calls)
    try:
        assert again.recipe.override(fx.CANNON).prices[0].price == 777
        assert "Restored the unsaved overrides of 1 part(s)" in again.status.text()
        again.discard_button.click()
        again.flush_draft()
        assert again.recipe.is_empty and not (tmp_path / "drafts" / "ship_parts_draft.json").exists()
    finally:
        again.shutdown()
        again.deleteLater()


def test_a_reopened_mod_shows_its_recipe(app, game, tmp_path):
    from cdmw.domain.ship_parts.recipe import PriceEdit, ShipPartEdit, ShipRecipe

    calls = []
    page, _catalog = _page(game, tmp_path, calls)
    try:
        recipe = ShipRecipe(overrides=(ShipPartEdit(item_key=fx.TURTLE, prices=(PriceEdit(1, 12),)),))
        page.set_recipe(recipe, "Opened Turtle: 1 override(s).")
        page.select_part(fx.TURTLE)
        assert page.editor.prices.item(0, 1).text() == "12" and "Opened Turtle" in page.status.text()
    finally:
        page.shutdown()
        page.deleteLater()


def test_the_page_is_built_and_read_only_when_shown(app, game, tmp_path, monkeypatch):
    from cdmw.ui.archive_browser.atmosphere_actions import ArchiveAtmosphereActionsMixin
    from cdmw.ui.archive_browser.ship_parts_actions import ArchiveShipPartsActionsMixin
    from tests.test_atmosphere_page import _Shell

    opened = []

    def fake_open(root, **_kwargs):
        opened.append(root)
        source = game.source()
        return source, service.load_ship_catalog(source)

    monkeypatch.setattr(service, "open_ship_catalog", fake_open)

    class Host(ArchiveAtmosphereActionsMixin, ArchiveShipPartsActionsMixin):
        def __init__(self) -> None:
            self.shell = _Shell(tmp_path / "cdmw.cfg")

        def _action_chart_root(self) -> str:
            return str(tmp_path / "game")

    monkeypatch.setattr(ArchiveAtmosphereActionsMixin, "_load_atmosphere", lambda *_a, **_k: None)
    host = Host()
    workspace = host.create_prefabs_world_workspace()
    try:
        slot = workspace.stack.widget(workspace.page_keys.index("ship_parts"))
        assert slot.page is None and opened == []
        workspace.show()
        workspace.show_page("ship_parts")
        app.processEvents()
        assert slot.page is not None and opened == [str(tmp_path / "game")]
        assert slot.page.catalog is not None and slot.page.parts.count() == 4
        workspace.show_page("atmosphere")
        workspace.show_page("ship_parts")
        app.processEvents()
        assert len(opened) == 1  # read once per game folder
        assert host._ship_parts_draft_path() == tmp_path / "drafts" / "ship_parts_draft.json"
        source = host._ship_parts_preview_source(slot.page.catalog.part(fx.PROW), 0)
        assert callable(source)
    finally:
        workspace.close()
        workspace.deleteLater()
        app.processEvents()
