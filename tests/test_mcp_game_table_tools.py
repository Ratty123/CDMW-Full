"""MCP gap plan item 13: Edit Game Table Values through typed tools."""
from __future__ import annotations

import json
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication, QLineEdit, QMessageBox, QWidget

from cdmw.core.static_table_records import TableFieldEdit
from tests.mcp_rail_helpers import RailClient
from tests.test_game_table_edits import layers
from tests.test_game_tables_editor import _Shell


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def browse(tmp_path, app, monkeypatch):
    import cdmw.services.settings_service as settings_service
    import cdmw.ui.archive_browser.game_table_actions as actions
    import cdmw.services.dmm_send as dmm_send
    import cdmw.ui.new_item.dmm_send_ui as dmm_send_ui
    from cdmw.services.game_table_edits import TableModResult

    written = {}

    def write(files, **kwargs):
        written.update(files=files, **kwargs)
        return TableModResult(kwargs["parent"] / kwargs["title"], False, kwargs["title"], tuple(files))

    ini = tmp_path / "cdmw.ini"
    monkeypatch.setattr(settings_service, "resolve_settings_file_path", lambda: ini)
    monkeypatch.setattr(dmm_send_ui, "resolve_settings_file_path", lambda: ini)
    # A real DMM install on the test machine must not be found.
    monkeypatch.setattr(dmm_send, "usual_dmm_places", lambda: [str(tmp_path / "no-usual-dmm")])
    monkeypatch.setattr(actions, "archive_table_layers", lambda root, table, **_kw: layers())
    monkeypatch.setattr(actions, "write_table_edit_mod", write)
    monkeypatch.setattr(actions, "composed_files", lambda layer: {"inventory.staticinfobody": (None, layer.body)})
    monkeypatch.setattr(QMessageBox, "information", lambda *args: None)

    class Browser(actions.ArchiveGameTableActionsMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.shell = _Shell()
            self.archive_package_root_edit = QLineEdit(str(tmp_path))

    browser = Browser()
    dmm = tmp_path / "DMM"
    (dmm / "mods").mkdir(parents=True)
    (dmm / "DMM.exe").write_bytes(b"")
    client = RailClient(tmp_path, window=SimpleNamespace(archive=browser, shell=browser.shell))
    yield client, browser, written, dmm
    from PySide6.QtCore import QEvent

    dialog = getattr(browser, "_game_table_dialog", None)
    if dialog is not None:
        dialog.close()
        dialog.deleteLater()
    browser.deleteLater()
    # Delete them now, not at some later test's event loop, so nothing of this test outlives it,
    # and flush the remembered DMM folder to this test's settings file before the file goes.
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    from cdmw.ui.widgets import _flush_requested_settings_syncs

    _flush_requested_settings_syncs()


def test_dye_materials_use_names_and_only_change_the_selected_tag(browse, monkeypatch):
    import cdmw.ui.archive_browser.game_table_actions as actions
    from cdmw.core.dye_material_tags import DYE_TABLE
    from tests.test_dye_material_tags import armor, dye_layer, edit

    client, browser, _, _ = browse
    row = armor()
    monkeypatch.setattr(actions, "archive_table_layers", lambda *args, **kwargs: [dye_layer(row)])
    client.ok("tables.editor_edit", action="open", table=DYE_TABLE)
    state = client.ok("tables.editor_state", row=row.key)
    assert state["values"][0]["current"] == "cloth"
    assert state["values"][0]["choices"] == ["cloth", "leather", "metal"]
    state = client.ok("tables.editor_edit", action="set", row=row.key, value=0, new_value="Metal")
    assert state["values"][0]["in_this_mod"] == state["changes"][0]["value"] == "metal"
    wrong = client.call("tables.editor_edit", action="set", row=row.key, value=0, new_value="fur")
    assert wrong["error"]["code"] == "invalid_arguments"
    assert browser._game_table_dialog.editor.edits() == (edit(row, 0, "metal"),)
    client.ok("tables.editor_edit", action="open", path=row.model_path)
    state = client.ok("tables.editor_state", query=row.model_path)
    assert [(line["row"], line["model"]) for line in state["rows"]] == [(row.key, row.model_path)]
    client.ok("tables.editor_edit", action="set", row=row.key, value=0, new_value="leather", same_slot=True)
    assert set(browser._game_table_dialog.editor.edits()) == {edit(row, 0, "leather"), edit(row, 3, "leather")}
    client.ok("tables.editor_edit", action="restore", row=row.key, value=0, same_slot=True)
    assert not browser._game_table_dialog.editor.edits()


def test_open_read_set_and_write_a_table_through_the_dialog(browse) -> None:
    client, browser, written, dmm = browse
    assert client.ok("tables.editor_state")["open"] is False
    state = client.ok("tables.editor_edit", action="open", table="inventory")
    assert state["loaded"] == "inventory" and state["can_write"] is False
    money = next(row for row in state["rows"] if row["name"] == "Money")
    values = client.ok("tables.editor_state", row=money["row"])["values"]
    slots = next(value for value in values if value["label"] == "Maximum slots")

    changed = client.ok("tables.editor_edit", action="set", row=money["row"], value=slots["value"], new_value=500)
    assert changed["can_write"] is True
    assert changed["changes"] == [{"change": 0, "table": "inventory", "table_name": changed["changes"][0]["table_name"],
                                   "row": money["row"], "target": "_maxSlotCount", "value": 500}]
    assert next(v for v in changed["values"] if v["value"] == slots["value"])["in_this_mod"] == 500

    wrong = client.call("tables.editor_edit", action="set", row=money["row"], value=slots["value"], new_value=70000)
    assert wrong["error"]["code"] == "invalid_arguments" and "Enter a value from" in wrong["error"]["message"]

    result = client.ok("tables.editor_write", name="Bigger bags", dmm_folder=str(dmm))
    assert result["dmm_mods_folder"] == str(dmm / "mods")
    assert written["title"] == "Bigger bags" and written["parent"] == dmm / "mods"
    assert written["edits"] == (TableFieldEdit("inventory", money["row"], "_maxSlotCount", 500),)
    assert browser.shell.status[-1] == ("Wrote game table mod Bigger bags.", False)


def test_dlc_rows_unknown_tables_and_removing_a_change(browse) -> None:
    client, browser, _written, _dmm = browse
    refused = client.call("tables.editor_edit", action="open", table="no_such_table")
    assert refused["error"]["code"] == "refused"
    assert client.call("tables.editor_edit", action="load", table="inventory")["error"]["code"] == "unavailable"

    state = client.ok("tables.editor_edit", action="open",
                      path="gamedata/binarystaticinfo__/bin/inventory.dlc_01.staticinfoheader")
    locked = next(row for row in state["rows"] if not row["can_change"])
    dlc = client.call("tables.editor_edit", action="set", row=locked["row"], value=0, new_value=1)
    assert dlc["error"]["code"] == "refused" and "DLC" in dlc["error"]["message"]

    character = next(row for row in state["rows"] if row["name"] == "Character")
    client.ok("tables.editor_edit", action="set", row=character["row"], value=0, new_value=480)
    assert len(client.ok("tables.editor_state")["changes"]) == 1
    assert client.ok("tables.editor_edit", action="remove", change=0)["changes"] == []
    assert client.call("tables.editor_edit", action="set", row=999999, value=0, new_value=1)["error"]["code"] == (
        "not_found")


def test_write_needs_a_dmm_folder_it_can_find(browse, tmp_path) -> None:
    client, _browser, _written, _dmm = browse
    client.ok("tables.editor_edit", action="open", table="inventory")
    missing = client.call("tables.editor_write", name="Mod")
    assert missing["error"]["code"] == "invalid_arguments" and "DMM.exe" in missing["error"]["message"]
    elsewhere = tmp_path / "not-dmm"
    elsewhere.mkdir()
    assert client.call("tables.editor_write", dmm_folder=str(elsewhere))["error"]["code"] == "not_found"


def test_a_given_dmm_folder_is_the_one_written_and_remembered(browse, tmp_path) -> None:
    from PySide6.QtCore import QSettings

    from cdmw.services.dmm_send import DMM_FOLDER_SETTING

    client, _browser, written, dmm = browse
    other = tmp_path / "OtherDMM"
    (other / "mods").mkdir(parents=True)
    (other / "DMM.exe").write_bytes(b"")
    settings = QSettings(str(tmp_path / "cdmw.ini"), QSettings.Format.IniFormat)
    settings.setValue(DMM_FOLDER_SETTING, str(other))
    settings.sync()

    state = client.ok("tables.editor_edit", action="open", table="inventory")
    # Nothing to write yet: the refusal leaves the remembered folder as it was.
    assert client.call("tables.editor_write", name="Given", dmm_folder=str(dmm))["error"]["code"] == "unavailable"
    assert QSettings(str(tmp_path / "cdmw.ini"), QSettings.Format.IniFormat).value(DMM_FOLDER_SETTING) == str(other)
    money = next(row for row in state["rows"] if row["name"] == "Money")
    values = client.ok("tables.editor_state", row=money["row"])["values"]
    slots = next(value for value in values if value["label"] == "Maximum slots")
    assert client.ok("tables.editor_edit", action="set", row=money["row"], value=slots["value"],
                     new_value=500)["can_write"] is True
    result = client.ok("tables.editor_write", name="Given", dmm_folder=str(dmm))
    assert result["dmm_mods_folder"] == str(dmm / "mods") and written["parent"] == dmm / "mods"
    assert QSettings(str(tmp_path / "cdmw.ini"), QSettings.Format.IniFormat).value(DMM_FOLDER_SETTING) == str(dmm)


def test_where_speed_prefabs_works_the_tabs_game_tables_page(browse, monkeypatch) -> None:
    import cdmw.ui.archive_browser.game_table_actions as actions
    from cdmw.services.game_table_edits import TableLayer
    from cdmw.ui.speed_prefabs.workspace import SpeedPrefabsWorkspace
    from tests.test_game_table_edits import table
    from tests.test_static_table_records import minimal_record

    client, browser, written, dmm = browse
    raw, width = minimal_record("gimmickinfo", 7, "Crate")
    body, header = table([(7, raw)], width=width)
    read = []
    monkeypatch.setattr(actions, "archive_table_layers",
                        lambda root, name, **_kw: read.append(name) or [TableLayer(name, header, body)])
    panel = actions.GameTableEditPanel(side_by_side=True, bulk=True)
    browser._attach_game_table_panel(panel)
    tab = SpeedPrefabsWorkspace((), load_set=lambda path: None, plan=lambda *args: (),
                                open_game_table=lambda name: browser._show_game_table(panel, name),
                                game_table_panel=panel)
    activated = []
    browser.shell._tool_widgets_by_key = {"speed_prefabs": tab}
    browser.shell._activate_tool_key = activated.append
    try:
        assert client.ok("tables.editor_state", where="speed_prefabs")["tables"] == ["aimovespeedinfo", "gimmickinfo"]
        other = client.call("tables.editor_edit", action="open", table="inventory", where="speed_prefabs")
        assert other["error"]["code"] == "invalid_arguments" and "gimmickinfo" in other["error"]["message"]

        state = client.ok("tables.editor_edit", action="open", table="gimmickinfo", where="speed_prefabs")
        assert activated == ["speed_prefabs"] and tab.current_page() == "tables"
        assert state["loaded"] == "gimmickinfo" and read == ["gimmickinfo"]  # the page's first visit read no other
        assert [row["name"] for row in state["rows"]] == ["Crate"]
        changed = client.ok("tables.editor_edit", action="set", row=7, value=0, new_value=2.5, where="speed_prefabs")
        assert [(edit["table"], edit["row"], edit["value"]) for edit in changed["changes"]] == [("gimmickinfo", 7, 2.5)]
        assert tab.state()["table_changes"] == 1
        assert client.ok("tables.editor_state")["open"] is False  # the dialog was never opened, and holds no change

        client.ok("tables.editor_write", name="Faster crates", dmm_folder=str(dmm), where="speed_prefabs")
        assert written["title"] == "Faster crates" and written["parent"] == dmm / "mods"
        assert written["edits"] == (TableFieldEdit("gimmickinfo", 7, "_pushObjectSpeedRate", 2.5),)

        # One factor on every matching row: the page's own row, its counts and its refusals.
        assert changed["scale"]["choices"] == ["push"] and changed["scale"]["button"] == "Add 1 matching rows"
        cleared = client.ok("tables.editor_edit", action="clear", where="speed_prefabs")
        assert cleared["changes"] == [] and cleared["change_count"] == 0 and not cleared["can_write"]
        left = client.ok("tables.editor_edit", action="scale", choice="push", factor=2, where="speed_prefabs")
        # The minimal row holds 0, outside the value's range: left as it is, and said.
        assert left["change_count"] == 0 and "1 values outside their range" in left["message"]
        wrong = client.call("tables.editor_edit", action="scale", choice="move", factor=2, where="speed_prefabs")
        assert wrong["error"]["code"] == "invalid_arguments" and "offers: push" in wrong["error"]["message"]
        none = client.call("tables.editor_edit", action="scale", choice="push", factor=2, query="wolf",
                           where="speed_prefabs")
        assert none["error"]["code"] == "not_found"
        client.ok("tables.editor_edit", action="open", table="gimmickinfo")  # the dialog has no such row
        refused = client.call("tables.editor_edit", action="scale", choice="push", factor=2)
        assert refused["error"]["code"] == "refused" and "speed_prefabs" in refused["error"]["message"]
    finally:
        tab.close()
        tab.deleteLater()


# ----- Game Tables (Authoring): relations, Used By, dry runs and the page --------------------------


@pytest.fixture
def tables(tmp_path, app, monkeypatch):
    """The read-only Game Tables tools on the studio tests' synthetic tables (inventory, skill,
    dropsetinfo), with the relation service the tools make replaced by one that reads them."""

    import cdmw.mcp.game_table_tools as tools
    import cdmw.mcp.read_tools as read_tools
    import cdmw.services.game_table_relation_service as relation_service
    from tests.game_tables_fixtures import Calls, service

    calls, made = Calls(), []

    def for_game(_root, *, language="eng", **_kwargs):
        made.append(language)
        return service(calls)

    monkeypatch.setattr(relation_service, "for_game", for_game)
    monkeypatch.setattr(read_tools, "_game_root", lambda _call: tmp_path)
    tools._RELATION_SERVICES.clear()
    tools._LOADED_TABLES.clear()
    yield RailClient(tmp_path), calls, made
    tools._RELATION_SERVICES.clear()
    tools._LOADED_TABLES.clear()


def test_relations_name_the_linked_rows_and_the_dlc_differences(tables) -> None:
    client, _calls, made = tables

    skill = client.ok("tables.relations", table="skill", key=3)
    assert skill["copy"] == "Base" and skill["name"] == "Skill_3"
    assert {"value": "_parentSkill", "table": "skill", "key": 2, "found": True, "name": "Skill_2"}.items() <= next(
        r for r in skill["references"] if r["value"] == "_parentSkill").items()
    bag = client.ok("tables.relations", table="inventory", key=2)
    assert bag["name"] == "Backpack" and bag["copy"] == "DLC_01 Override"
    assert bag["dlc_differences"] == [{"value": "_defaultSlotCount", "base": 50, "dlc_01": 60}]
    assert made == ["eng"]  # one service for the game, kept between calls

    assert client.call("tables.relations", table="skill", key=99)["error"]["code"] == "not_found"
    assert client.call("tables.relations", table="no_such_table", key=1)["error"]["code"] == "invalid_arguments"
    bad = client.call("tables.relations", table="skill", key=1, language="../eng")
    assert bad["error"]["code"] == "invalid_arguments"


def test_used_by_builds_its_index_once(tables) -> None:
    client, calls, _made = tables

    first = client.ok("tables.used_by", table="skill", key=1)
    assert first["index_was_built"] and first["used_by"] == [
        {"table": "skill", "key": 2, "string_key": "Skill_2", "value": "_parentSkill"}]
    reads = list(calls.layers)
    again = client.ok("tables.used_by", table="skill", key=2)
    assert not again["index_was_built"] and [row["key"] for row in again["used_by"]] == [3]
    assert calls.layers == reads


def _recipe(recipe_id, operation, rows=None):
    selector = ({"kind": "query", "where": [{"field": "_maxSlotCount", "op": "lt", "value": 300}]}
                if rows is None else {"kind": "row", "key": rows})
    return {"format": "cdmw_cdpatch_v1", "id": recipe_id, "rules": [
        {"id": "r1", "table": "inventory", "selector": selector, "target": "_maxSlotCount", "operation": operation}]}


def test_a_dry_run_lists_changes_health_and_conflicts_and_writes_nothing(tables, tmp_path) -> None:
    client, _calls, _made = tables
    double = _recipe("double", {"op": "multiply", "factor": 2, "max": 600})

    one = client.ok("tables.cdpatch_dry_run", recipe=double)
    assert one["health"] == "Auto-Rebasable" and not one["blocked"] and one["change_count"] == 2
    assert {(c["key"], c["copy"], c["before"], c["after"]) for c in one["changes"]} == {
        (1, "Base", 240, 480), (2, "DLC_01", 240, 480)}
    # The DLC-only bag matches too, but DMM takes no mod copy of a DLC table: it is skipped and counted.
    rule = one["recipes"][0]["rules"][0]
    assert rule["rows_matched"] == 3 and rule["skipped"] == {"dlc_only": 1}

    fixed = _recipe("fixed", {"op": "set", "value": 250}, rows=1)
    clash = client.ok("tables.cdpatch_dry_run", recipes=[double, fixed])
    assert clash["blocked"] and "recipe 1 makes it 480" in clash["conflicts"][0]
    settled = client.ok("tables.cdpatch_dry_run", recipes=[double, fixed], priority=["recipe 2", "recipe 1"])
    assert not settled["blocked"] and {(c["key"], c["after"]) for c in settled["changes"]} == {(1, 480), (2, 480)}

    mod = tmp_path / "mods" / "Bigger bags"
    mod.mkdir(parents=True)
    (mod / "manifest.json").write_text(json.dumps({"title": "Bigger bags", "cdpatch_recipes": [double]}),
                                       encoding="utf-8")
    before = (mod / "manifest.json").read_bytes(), (mod / "manifest.json").stat().st_mtime_ns
    from_mod = client.ok("tables.cdpatch_dry_run", mod_folders=[str(mod)])
    assert from_mod["recipes"][0]["owner"] == "Bigger bags" and from_mod["change_count"] == 2
    assert ((mod / "manifest.json").read_bytes(), (mod / "manifest.json").stat().st_mtime_ns) == before
    assert sorted(path.name for path in tmp_path.iterdir()) == ["mods", "rail-audit.jsonl", "rail.ini"]

    broken = client.call("tables.cdpatch_dry_run", recipe={**double, "rules": [{"op": "eval"}]})
    assert broken["error"]["code"] == "invalid_arguments" and "not valid" in broken["error"]["message"]
    both = client.call("tables.cdpatch_dry_run", recipe=double, mod_folders=[str(mod)])
    assert both["error"]["code"] == "invalid_arguments"
    relative = client.call("tables.cdpatch_dry_run", recipe_path="recipe.cdpatch")
    assert relative["error"]["code"] == "invalid_arguments"


def test_two_calls_for_one_table_read_it_once() -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    import time

    import cdmw.mcp.game_table_tools as tools

    started, reads = Barrier(2), []

    def load(table, *, stop_event=None):
        reads.append(table)
        time.sleep(0.3)
        return SimpleNamespace(table=table)

    service = SimpleNamespace(game_root="C:/game", language="eng", load=load)
    call = SimpleNamespace(check_cancelled=lambda: None, cancel_event=None)

    def ask():
        started.wait(5)
        return tools._loaded(call, service, "skill")

    tools._LOADED_TABLES.clear()
    try:
        with ThreadPoolExecutor(2) as pool:
            first, second = pool.submit(ask), pool.submit(ask)
            assert first.result(10) is second.result(10)
        assert reads == ["skill"]
    finally:
        tools._LOADED_TABLES.clear()
