"""`ui_hud_*` MCP tools through the real tool table and server, on the headless studio."""

from __future__ import annotations

import json
from pathlib import Path

from cdmw.core.uibinary_codec import decode_uibinary
from cdmw.domain.ui_hud.layout_edits import node_at
from tests.mcp_rail_helpers import RailClient
from tests.test_ui_hud_studio_widget import studio  # noqa: F401 - the shared headless studio fixture
from tests.ui_hud_fixtures import LAYOUT_FILE


def _client(tmp_path, widget):
    return RailClient(tmp_path, widgets={"ui_hud_studio": widget})


def test_state_reads_the_recipe_and_canvas_boxes_without_changing_the_canvas(studio, tmp_path):  # noqa: F811
    client = _client(tmp_path, studio)
    state = client.ok("ui_hud.state", viewport="32:9")
    assert state["ready"] and state["counts"] == {"css": 0, "layout": 0, "replacements": 0}
    canvas = state["canvas"]
    assert canvas["badge"] == "Approximate Layout Preview" and canvas["viewport"] == "32:9"
    assert canvas["safe_zone"] == [420.0, 0.0, 3000.0, 1080.0] and len(canvas["boxes"]) == 7
    assert studio.extra_pages["canvas"].viewport.currentData() == "16:9"      # a read changes nothing


def test_edit_tweaks_css_presets_undo_and_canvas_view(studio, tmp_path):  # noqa: F811
    client = _client(tmp_path, studio)
    state = client.ok("ui_hud.edit", action="tweak", target="minimap", dx=25, opacity=0.5)
    assert state["tweaks"]["minimap"] == {"dx": 25, "opacity": 0.5}
    assert studio.quick_tweaks.rows["minimap"].dx.value() == 25
    state = client.ok("ui_hud.edit", action="tweak", target="minimap", dy=-5)      # merges with the last state
    assert state["tweaks"]["minimap"] == {"dx": 25, "dy": -5, "opacity": 0.5}
    client.ok("ui_hud.edit", action="css", file="ui/xml/gamecommon.css", selector=".ui-view-max-size",
              property="max-width", value="1920px")
    assert any(e.property == "max-width" for e in studio.recipe.css)
    bad = client.call("ui_hud.edit", action="css", file="ui/xml/gamecommon.css", selector=".x",
                      property="color", value="red; display: none")
    assert bad["error"]["code"] == "invalid_arguments"
    assert client.ok("ui_hud.edit", action="undo")["redo"]
    assert not any(e.property == "max-width" for e in studio.recipe.css)
    assert client.ok("ui_hud.edit", action="redo")["counts"]["css"] >= 3
    preset = client.ok("ui_hud.edit", action="preset", preset="compact")      # replaces without a prompt
    assert preset["preset"] == "compact" and preset["undo"] and studio.recipe.tweaks
    client.ok("ui_hud.edit", action="canvas_view", viewport="21:9", frame="max-size-21-9", mode="crosshair")
    canvas = studio.extra_pages["canvas"]
    assert canvas.viewport.currentData() == "21:9" and studio.tabs.currentWidget() is canvas
    assert [box["id"] for box in client.ok("ui_hud.state")["canvas"]["boxes"]] == ["crosshair"]
    assert client.ok("ui_hud.edit", action="clear")["counts"] == {"css": 0, "layout": 0, "replacements": 0}


def test_layout_read_and_edit_then_export_and_save_recipe(studio, tmp_path):  # noqa: F811
    client = _client(tmp_path, studio)
    listing = client.ok("ui_hud.layout")
    assert listing["layouts"] == [LAYOUT_FILE]
    rows = client.ok("ui_hud.layout", file=LAYOUT_FILE, find="label")["rows"]
    assert rows[0]["path"] == "root/0/0" and rows[0]["texts"] == ["Hello", "$#x.f()$"]
    whole = client.ok("ui_hud.layout", file=LAYOUT_FILE)
    assert whole["dialect"] == "N" and not next(r for r in whole["rows"] if r["path"] == "root/0/1")["editable"]
    client.ok("ui_hud.edit", action="layout", file=LAYOUT_FILE, path="root/0/0", op="text", key="0", value="Bye")
    refused = client.call("ui_hud.edit", action="layout", file=LAYOUT_FILE, path="root/0/1", op="classes",
                          value="x")
    assert refused["error"]["code"] == "invalid_arguments" and "override" in refused["error"]["message"]
    assert client.call("ui_hud.layout", file="ui/bin__/nope.uibinary")["error"]["code"] == "not_found"
    mods = tmp_path / "mods"
    mods.mkdir()
    exported = client.ok("ui_hud.export", folder=str(mods), title="Rail HUD", author="Tester")
    folder = Path(exported["folder"])
    assert folder.parent == mods and folder.is_dir() and LAYOUT_FILE in exported["files"]
    written = decode_uibinary((folder / LAYOUT_FILE).read_bytes())
    assert node_at(written.data, ("root", 0, 0))["texts"][0] == "Bye"
    recipe = tmp_path / "hud.json"
    assert client.ok("ui_hud.save_recipe", path=str(recipe))["saved"] == str(recipe)
    assert json.loads(recipe.read_text(encoding="utf-8"))["dom"][0]["value"] == "Bye"
    again = client.call("ui_hud.save_recipe", path=str(recipe))                     # outputs never overwrite
    assert again["error"]["code"] == "refused"
