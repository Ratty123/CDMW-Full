"""The read-only `.cdmwproj`, Conflict Inspector and Patch Health AI tools (plan #6 M3)."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import time
from types import SimpleNamespace

import pytest

from cdmw.mcp import project_tools as module
from cdmw.mcp.errors import ToolError
from cdmw.mcp.names import READ
from cdmw.mcp.schema import validate_arguments
from cdmw.mcp.server import ToolCall
from tests.test_dmm_conflict_inspector import fingerprint
from tests.test_patch_health import World

TOOLS = {tool.name: tool for tool in module.project_tools()}


class Settings:
    def __init__(self, values):
        self.values = values

    def value(self, key, default=None):
        return self.values.get(key, default)


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


@pytest.fixture
def run(world, tmp_path, monkeypatch):
    from cdmw.services import cdmwproj_build as build
    from cdmw.services import patch_health_service
    from cdmw.services.dmm_send import DMM_FOLDER_SETTING
    from tests.test_patch_health import context as health_context

    # The fixture game is loose files; the tools' archive readers are swapped for loose ones.
    monkeypatch.setattr(build, "default_build_context",
                        lambda game, stop_event=None: build.BuildContext(world.game, build.LooseGameReader(world.game)))
    monkeypatch.setattr(build, "ArchiveGameReader", lambda game, stop_event=None: build.LooseGameReader(game))
    monkeypatch.setattr(patch_health_service, "health_context", lambda game, stop_event=None: health_context(world.game))

    window = SimpleNamespace(_mesh_saved_work_root=lambda: tmp_path / "drafts",
                             settings=Settings({DMM_FOLDER_SETTING: str(world.loadout.dmm)}))
    context = SimpleNamespace(game_folder=lambda: str(world.game), window=window, ui_call=lambda fn: fn())

    def call(name, **arguments):
        tool = TOOLS[name]
        return tool.handler(ToolCall(tool, validate_arguments(arguments, tool.input_schema), context))

    return call


def test_the_four_tools_are_read_only_experimental_and_strict():
    assert set(TOOLS) == {"mods.project_list", "mods.project_inspect", "mods.dmm_conflict_scan",
                          "mods.dmm_patch_health_audit"}
    for tool in TOOLS.values():
        assert tool.effect == READ and tool.family == "mods" and "read-only" in tool.description
        assert tool.input_schema["additionalProperties"] is False


def test_the_catalogue_and_coverage_carry_them():
    from cdmw.mcp.catalogue import typed_tools
    from cdmw.mcp.coverage import load_coverage

    names = {tool.name for tool in typed_tools()}
    assert set(TOOLS) <= names
    rows = {row["id"]: row for row in load_coverage()["capabilities"]}
    for name in TOOLS:
        assert rows[name]["tool"] == name and rows[name]["class"] == "read"


def test_project_list_and_inspect(run, world):
    listed = run("mods.project_list")
    (workspace,) = listed["workspaces"]
    assert workspace["name"] == "Outfit" and workspace["available"]
    by_id = run("mods.project_inspect", project_id=workspace["id"])
    assert {item["kind"] for item in by_id["components"]} == {"ui_hud_edit", "loose_files"}
    assert by_id["witness"]["files"] == 2
    planned = run("mods.project_inspect", folder=str(world.project_dir), plan=True)
    assert not planned["plan"]["blocked"] and planned["plan"]["files"] == 2
    with pytest.raises(ToolError):
        run("mods.project_inspect")
    with pytest.raises(ToolError):
        run("mods.project_inspect", folder=str(world.tmp / "nowhere"))


def test_conflict_scan_reads_the_loadout_and_never_writes(run, world):
    before = fingerprint(world.loadout.dmm, world.game)
    result = run("mods.dmm_conflict_scan", report=True)
    assert result["read_only"] and result["matching"] == 1
    (conflict,) = result["conflicts"]
    assert {conflict["winner"], *(loser["name"] for loser in conflict["losers"])} == {"CDMW Strings", "Their Strings"}
    assert "report" in result and str(world.tmp) not in str(result["report"])
    dry = run("mods.dmm_conflict_scan", project_folder=str(world.project_dir), semantics=False)
    assert dry["dry_run"]["title"] == "Outfit" and dry["dry_run"]["files"] == 2
    time.sleep(0.01)
    assert fingerprint(world.loadout.dmm, world.game) == before


def test_patch_health_audit_reports_every_tier_without_rebasing(run, world):
    world.patch()
    before = fingerprint(world.loadout.mods, world.output)
    result = run("mods.dmm_patch_health_audit", report=True)
    tiers = {item["name"]: item["tier"] for item in result["verdicts"]}
    assert tiers["Their Strings"] == "unverified_third_party"
    assert tiers["Outfit"] == "auto_rebasable" and tiers["CDMW Strings"] == "auto_rebasable"
    assert sum(result["counts"].values()) == 3
    assert fingerprint(world.loadout.mods, world.output) == before, "an audit never rebases"
