"""The experimental `atmosphere.` tools against owned synthetic presets."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from types import SimpleNamespace

import pytest

from cdmw.domain.atmosphere import catalog
from cdmw.mcp import atmosphere_tools as module
from cdmw.mcp.errors import ToolError
from cdmw.mcp.names import EDIT, OUTPUT, READ
from cdmw.mcp.schema import validate_arguments
from cdmw.mcp.server import ToolCall
from cdmw.services import atmosphere_service as service
from tests.test_atmosphere_page import _located
from tests.test_atmosphere_service import OUTDOOR, TORNADO, WEATHER

TOOLS = {tool.name: tool for tool in module.atmosphere_tools()}


@pytest.fixture
def library(tmp_path):
    located, payloads = _located(tmp_path)
    return service.load_atmosphere_library(located, lambda entry: payloads[entry.path])


@pytest.fixture
def run(library, monkeypatch, tmp_path):
    monkeypatch.setattr(module, "_library", lambda context, stop_event=None: library)
    context = SimpleNamespace(game_folder=lambda: str(tmp_path / "game"), window=None, settings=None)

    def call(name, **arguments):
        tool = TOOLS[name]
        return tool.handler(ToolCall(tool, validate_arguments(arguments, tool.input_schema), context))

    return call


def test_every_tool_is_experimental_in_its_family_and_asks_when_it_changes_or_writes() -> None:
    assert set(TOOLS) == {"atmosphere.workspace", "atmosphere.workspace_edit", "atmosphere.presets",
                          "atmosphere.preset", "atmosphere.diff", "atmosphere.check", "atmosphere.batch",
                          "atmosphere.export", "atmosphere.mod"}
    for tool in TOOLS.values():
        assert tool.family == "atmosphere" and "Experimental" in tool.description
        assert tool.input_schema["additionalProperties"] is False
        expected = OUTPUT if tool.name.endswith("export") else EDIT if tool.name.endswith("_edit") else READ
        assert tool.effect == expected, tool.name
    assert TOOLS["atmosphere.export"].output_folders == ("folder",)


def test_presets_preset_and_diff(run) -> None:
    listed = run("atmosphere.presets")
    paths = {row["path"]: row for row in listed["presets"]}
    assert paths[TORNADO]["dlc_only"] and paths[WEATHER]["set"] > 0
    assert [row["key"] for row in listed["sections"]] == [key for key, _title in catalog.SECTIONS]
    one = run("atmosphere.preset", path=WEATHER, section="weather")
    fields = {row["key"]: row for row in one["fields"]}
    assert fields["WeatherConstant._cloudiness"]["present"] and fields["WeatherConstant._cloudiness"]["value"] == 0.5
    assert fields["WeatherConstant._mieScatterColor"]["value"] == "#ff2419ff"
    assert fields["WeatherConstant._precipitation"]["presence_editable"] and not fields[
        "WeatherConstant._precipitation"]["present"]
    assert all(row["section"] == "weather" for row in one["fields"])
    lights = run("atmosphere.preset", path=catalog.LIGHT_PRESET_XML)
    assert any(row["key"] == "light:Lux.Sun.Value" for row in lights["fields"])
    rows = run("atmosphere.diff", left=WEATHER, right=OUTDOOR)["rows"]
    assert any(row["key"] == "WeatherConstant._cloudiness" for row in rows)
    with pytest.raises(ToolError):
        run("atmosphere.preset", path="object/elsewhere.prefab")


def test_check_batch_export_and_mod(run, tmp_path) -> None:
    edits = {"files": {WEATHER: {"values": {"WeatherConstant._cloudiness": 0.1},
                                 "presence": {"WeatherConstant._precipitation": True}}}}
    problems = run("atmosphere.check", edits=edits)
    assert problems["problems"] and "Give WeatherConstant._precipitation a value" in problems["problems"][0]
    edits["files"][WEATHER]["values"]["WeatherConstant._precipitation"] = 0.3
    checked = run("atmosphere.check", edits=edits)
    assert checked["problems"] == [] and checked["changed"][0]["bytes_after"] == checked["changed"][0]["bytes_before"] + 4
    batch = run("atmosphere.batch", key="ScenePostProcessing._filmGrainRatio", value=0, paths=[WEATHER, OUTDOOR])
    assert {row["outcome"] for row in batch["outcomes"]} == {service.SET}
    folder = tmp_path / "mods"
    folder.mkdir()
    result = run("atmosphere.export", edits=edits, folder=str(folder), title="Rainy", zip=True)
    assert result["files"] == [WEATHER] and result["zip"].endswith(".zip")
    mod = run("atmosphere.mod", folder=result["folder"])
    assert mod["title"] == "Rainy" and mod["edits"]["files"][WEATHER]["presence"] == {
        "WeatherConstant._precipitation": True}
    with pytest.raises(ToolError, match="not one of the files"):
        run("atmosphere.check", edits={"files": {"object/elsewhere.prefab": {}}})
    with pytest.raises(ToolError, match="local files"):
        run("atmosphere.check", edits={"files": {}, "texture_files": {"texture/moon.dds": "C:/x/moon.dds"}})


def _tab(library, tmp_path):
    from PySide6.QtWidgets import QApplication

    from cdmw.ui.prefabs_world.atmosphere_page import AtmosphereActions, AtmospherePage
    from cdmw.ui.prefabs_world.workspace import PrefabsWorldWorkspace

    QApplication.instance() or QApplication([])
    page = AtmospherePage(AtmosphereActions())
    page.set_library(library)
    workspace = PrefabsWorldWorkspace(page)
    activated: list[str] = []
    window = SimpleNamespace(shell=SimpleNamespace(_tool_widgets_by_key={"prefabs_world": workspace},
                                                   _activate_tool_key=activated.append))
    context = SimpleNamespace(window=window, settings=None, game_folder=lambda: str(tmp_path))

    def call(name, **arguments):
        tool = TOOLS[name]
        return tool.handler(ToolCall(tool, validate_arguments(arguments, tool.input_schema), context))

    return page, call, activated


def test_workspace_tools_work_the_pages_own_controls(library, tmp_path) -> None:
    page, call, activated = _tab(library, tmp_path)
    try:
        state = call("atmosphere.workspace", path=WEATHER)
        assert activated == ["prefabs_world"] and state["current"] == WEATHER and state["presets"] == 4
        state = call("atmosphere.workspace_edit", action="set_value", path=WEATHER, key="WeatherConstant._cloudiness",
                     value=0.2)
        assert state["edits"]["files"][WEATHER]["values"] == {"WeatherConstant._cloudiness": 0.2}
        state = call("atmosphere.workspace_edit", action="override", path=WEATHER,
                     key="WeatherConstant._precipitation", present=True)
        assert state["edits"]["files"][WEATHER]["presence"] == {"WeatherConstant._precipitation": True}
        assert page.find_row("WeatherConstant._precipitation").text(2) == "Override: added by this mod"
        with pytest.raises(ToolError, match="colour"):
            call("atmosphere.workspace_edit", action="override", path=OUTDOOR, key="WeatherConstant._mieScatterColor",
                 present=True)
        state = call("atmosphere.workspace_edit", action="batch", key="ScenePostProcessing._vignettingRatio",
                     value=0, paths=[WEATHER, OUTDOOR], override=True)
        assert state["edits"]["files"][OUTDOOR]["presence"] == {"ScenePostProcessing._vignettingRatio": True}
        state = call("atmosphere.workspace_edit", action="starter", starter="clean_lens", paths=[WEATHER])
        assert state["edits"]["files"][WEATHER]["values"]["ScenePostProcessing._filmGrainRatio"] == 0.0
        with pytest.raises(ToolError):
            call("atmosphere.workspace_edit", action="set_value", path=WEATHER, key="WeatherConstant._cloudiness",
                 value="lots")
        assert service.check_edits(library, page.edits) == ()
        state = call("atmosphere.workspace_edit", action="discard_all")
        assert state["edit_count"] == 0
    finally:
        page.shutdown()
        page.deleteLater()
