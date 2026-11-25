"""The experimental `ship.` tools and New ship part's `new_item.` tools against the synthetic ship game."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from cdmw.mcp import ship_tools as module
from cdmw.mcp.errors import ToolError
from cdmw.mcp.names import EDIT, OUTPUT, READ
from cdmw.mcp.schema import validate_arguments
from cdmw.mcp.server import ToolCall
from cdmw.services import ship_parts_service as service
from tests import ship_parts_fixtures as fx

TOOLS = {tool.name: tool for tool in module.ship_tools()}


@pytest.fixture
def game(tmp_path, monkeypatch):
    fx.install_fake_prefabs(monkeypatch)
    return fx.Game(tmp_path / "game")


@pytest.fixture
def run(game, monkeypatch, tmp_path):
    source = game.source()
    catalog = service.load_ship_catalog(source)
    monkeypatch.setattr(module, "_ready", lambda context, stop_event=None: (source, catalog))
    (tmp_path / "game").mkdir(exist_ok=True)
    context = SimpleNamespace(game_folder=lambda: str(tmp_path / "game"), window=None, settings=None)

    def call(name, **arguments):
        tool = TOOLS[name]
        return tool.handler(ToolCall(tool, validate_arguments(arguments, tool.input_schema), context))

    return call


def test_every_tool_is_experimental_in_its_family_and_asks_when_it_changes_or_writes():
    assert set(TOOLS) == {"ship.workspace", "ship.queue", "ship.parts", "ship.part", "ship.plan", "ship.export",
                          "ship.mod"}
    for tool in TOOLS.values():
        assert tool.family == "ship" and "Experimental" in tool.description
        assert tool.input_schema["additionalProperties"] is False
        expected = OUTPUT if tool.name == "ship.export" else EDIT if tool.name == "ship.queue" else READ
        assert tool.effect == expected, tool.name
    assert TOOLS["ship.export"].output_folders == ("folder",)
    from cdmw.mcp.new_item_tools import new_item_tools

    ship_items = {tool.name: tool for tool in new_item_tools() if "ship_part" in tool.name}
    assert {name: tool.effect for name, tool in ship_items.items()} == {
        "new_item.ship_part_state": READ, "new_item.ship_part_open": EDIT, "new_item.ship_part_set": EDIT,
        "new_item.ship_part_build": OUTPUT}


def test_parts_and_part_read_the_graph(run):
    listed = run("ship.parts", slot="ShipCannon")
    assert [row["item_key"] for row in listed["parts"]] == [fx.CANNON, fx.TURTLE]
    assert listed["shops"][0]["name"] == "Store_Del_Shipitem_01" and "ShipSail" in listed["slots"]
    prow = run("ship.part", item_key=fx.PROW)
    assert prow["gimmicks"] == [1012188, 1013602] and prow["pipeline"] == "static"
    root = prow["tree"][0]["root"]
    assert root["materials"] == [fx.PROW_PAMI] and root["children"][0]["transform"]["translation"] == [0.5, 2.0, -1.0]
    assert prow["missing"] == ["object/texture/lamp_missing.dds"]
    assert prow["cross_hull"]["standard"] == "shipped" and prow["cross_hull"]["large"].startswith("refused")
    turtle = run("ship.part", item_key=fx.TURTLE)
    assert turtle["cross_hull"]["large"] == f"unlock from {fx.CANNON}"
    assert turtle["shared_files"] == {fx.CANNON_PAMI: [fx.CANNON, fx.TURTLE]}
    with pytest.raises(ToolError, match="not a ship part"):
        run("ship.part", item_key=1001)


def test_plan_writes_nothing_and_export_writes_a_dmm_mod(run, game, tmp_path):
    recipe = {"overrides": [{"item_key": fx.SAIL, "prices": [{"currency": 1, "price": 9}]}],
              "clones": [{"donor": fx.CANNON, "names": {"eng": "Big Gun"}, "clone_id": "gun"}]}
    before = dict(game.files)
    plan = run("ship.plan", recipe=recipe)
    assert plan["clones"]["gun"]["item_key"] == 1990000 and fx.tables_path("iteminfo.dlc_01") in plan["changed"]
    assert game.files == before and "Nothing was written" in plan["note"]
    with pytest.raises(ToolError, match="local files"):
        run("ship.plan", recipe={"overrides": [{"item_key": fx.PROW, "meshes": [{"target": fx.PROW_PAM,
                                                                                    "source": "C:/x.pam"}]}]})
    with pytest.raises(ToolError, match="No shipped ShipFigurehead part fits"):
        run("ship.plan", recipe={"overrides": [{"item_key": fx.PROW, "hulls": ["panokseon"]}]})
    mods = tmp_path / "mods"
    mods.mkdir()
    written = run("ship.export", recipe=recipe, folder=str(mods), title="AI Ships")
    assert written["clones"] == {"gun": 1990000} and "DMM 5.2.2" in written["note"]
    read = run("ship.mod", folder=written["folder"])
    assert read["title"] == "AI Ships" and read["clones"]["gun"]["item_key"] == 1990000
    assert read["recipe"]["overrides"][0]["prices"] == [{"currency": 1, "price": 9}]
    manifest = json.loads((mods / "AI Ships" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["generator"] == service.GENERATOR


def test_queue_puts_overrides_in_the_page_for_review(run, game, tmp_path, monkeypatch):
    import cdmw.mcp.rail_actions as rail
    from cdmw.ui.prefabs_world.ship_parts_page import ShipPartsActions, ShipPartsPage

    QApplication.instance() or QApplication([])
    clones = []
    page = ShipPartsPage(ShipPartsActions(clone=clones.append))
    page.set_catalog(service.load_ship_catalog(game.source()))
    monkeypatch.setattr(module, "_ship_page", lambda call, show=True: page)
    monkeypatch.setattr(rail, "ui", lambda call, operation, *a, **k: operation())
    try:
        state = run("ship.queue", recipe={"overrides": [{"item_key": fx.SAIL, "prices": [{"currency": 1, "price": 3}]}],
                                          "clones": [{"donor": fx.PROW, "names": {"eng": "Gold"}}]})
        assert state["overridden"] == [fx.SAIL] and clones == [fx.PROW] and state["clone_opened"] == fx.PROW
        assert "review them" in page.status.text()
        with pytest.raises(ToolError, match="different values"):
            run("ship.queue", recipe={"overrides": [{"item_key": fx.SAIL, "prices": [{"currency": 1, "price": 4}]}]})
        with pytest.raises(ToolError, match="Not ship parts"):
            run("ship.queue", recipe={"overrides": [{"item_key": 4242, "prices": [{"currency": 1, "price": 4}]}]})
        state = run("ship.workspace", item_key=fx.CANNON)
        assert state["current"] == fx.CANNON and state["ready"] and state["listed"] == 4
    finally:
        page.shutdown()
        page.deleteLater()
