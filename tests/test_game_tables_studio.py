"""Game Tables studio, headless: rows, locks, links, breadcrumbs, Used By, layers, preview, recipe."""

from __future__ import annotations

import json
import struct

import pytest
from PySide6.QtWidgets import QApplication

from cdmw.core._compact_static_schema import READERS, TABLE_READERS
from cdmw.services.game_table_edits import TableLayer
from cdmw.services.game_table_relation_service import GameTableRelationService
from tests.compact_item_fixtures import table, text
from tests.test_game_table_edits import layers as inventory_layers
from tests.test_static_table_records import _key_width, _minimal


def app():
    return QApplication.instance() or QApplication([])


def skill_row(key: int, parent: int, cooltime: int) -> bytes:
    out = bytearray()
    _minimal(READERS[TABLE_READERS["skill"]], out, {
        "_stringKey": text(f"Skill_{key}"), "_key": key.to_bytes(_key_width("skill"), "little"),
        "_parentSkill": struct.pack("<I", parent), "_cooltime": struct.pack("<I", cooltime),
        "_maxLevel": struct.pack("<I", 5)})
    return bytes(out)


def skill_layers():
    body, header = table([(1, skill_row(1, 0, 10)), (2, skill_row(2, 1, 20)), (3, skill_row(3, 2, 0))],
                         width=_key_width("skill"))
    return [TableLayer("skill", header, body)]


def dropset_layers():
    from tests.test_cdpatch_compiler import dropset

    body, header = table([(1024, dropset(1024, "DropSet_Boss_Example", [500000, 1000000, 250000])),
                          (2048, dropset(2048, "DropSet_Full", [1000000]))], width=4)
    return [TableLayer("dropsetinfo", header, body)]


def named_inventory_layers():
    """inventory_layers() with a localized-name key in each bag's name field."""
    from tests.test_static_table_records import inventory_row

    def named(key, name, default, maximum):
        raw = bytearray(inventory_row(key, name, default, maximum))
        # The second LocalStringInfo (the bag's name) sits 13 + 4 bytes before the two cooltimes and the list.
        at = len(raw) - 4 - 8 - (1 + 8 + 4)
        raw[at + 1:at + 9] = struct.pack("<Q", 7000 + key)
        return bytes(raw)

    base_body, base_header = table([(1, named(1, "Money", 20, 240)), (2, named(2, "Character", 50, 240)),
                                    (3, named(3, "Quest", 300, 300))], width=2)
    dlc_body, dlc_header = table([(2, named(2, "Character", 60, 240)), (9, named(9, "DlcHouse", 10, 99))], width=2)
    return [TableLayer("inventory", base_header, base_body), TableLayer("inventory.dlc_01", dlc_header, dlc_body)]


class Calls:
    def __init__(self):
        self.layers = []
        self.factory = 0


def service(calls: Calls):
    data = {"inventory": named_inventory_layers(), "skill": skill_layers(), "dropsetinfo": dropset_layers()}

    def layers(name, _stop):
        calls.layers.append(name)
        if name not in data:
            raise ValueError(f"The game archives have no {name} table.")
        return data[name]

    return GameTableRelationService(layers, texts=lambda category, _stop: {"7001": "Coin Purse", "7002": "Backpack"}
                                    if category == "inventory" else {}, identity=lambda _stop: {"exe": "test"})


@pytest.fixture
def studio(tmp_path):
    from cdmw.ui.game_tables.studio import GameTablesStudio

    app()
    calls = Calls()

    def factory():
        calls.factory += 1
        return service(calls)

    saved = {"path": str(tmp_path / "recipe.cdpatch")}
    widget = GameTablesStudio(service_factory=factory, synchronous=True,
                              choose_save_path=lambda _title, _pattern: saved["path"],
                              choose_open_path=lambda _title, _pattern: saved["path"],
                              choose_dmm_folder=lambda: tmp_path / "mods", confirm=lambda _text: True)
    widget.calls, widget.saved = calls, saved
    yield widget
    widget.request_shutdown()
    widget.deleteLater()


def values(widget):
    return {widget.values.item(r, 0).text(): (widget.values.item(r, 1).text(), widget.values.item(r, 2).text(),
                                              widget.values.item(r, 3).text())
            for r in range(widget.values.rowCount())}


def test_building_the_studio_reads_nothing(studio):
    assert studio.calls.factory == 0 and studio.calls.layers == [] and studio.loaded is None
    assert not studio.back_button.isEnabled() and not studio.export_button.isEnabled()


def test_rows_carry_layer_badges_and_late_names(studio):
    studio.open_table("inventory")

    model = studio.rows_model
    rows = {model.data(model.index(r, 0)): (model.data(model.index(r, 1)), model.data(model.index(r, 3)))
            for r in range(model.rowCount())}
    assert rows == {"1": ("Coin Purse", "Base"), "2": ("Backpack", "DLC_01 Override"), "3": ("Quest", "Base"),
                    "9": ("DlcHouse", "DLC_01 Only")}
    studio.filter.setText("backpack")
    assert model.rowCount() == 1 and model.row_at(0).key == 2
    assert studio.calls.factory == 1


def test_values_show_what_a_recipe_may_change_and_the_experimental_toggle(studio):
    studio.open_row("inventory", 1)

    by_name = {label.rsplit("(", 1)[-1].rstrip(")"): cells for label, cells in values(studio).items()}
    assert by_name["_key"][1] == "Locked: row identity"
    assert by_name["_maxSlotCount"][1] == "Editable" and by_name["_maxSlotCount"][0] == "240"
    assert by_name["_isMoveableInventory"][1] == "Locked"
    targets = [studio.builder.target.itemData(i) for i in range(studio.builder.target.count())]
    assert "_maxSlotCount" in targets and "_key" not in targets and "_isMoveableInventory" not in targets

    studio.experimental.setChecked(True)

    by_name = {label.rsplit("(", 1)[-1].rstrip(")"): cells for label, cells in values(studio).items()}
    assert studio.loaded.experimental and studio.current_row().key == 1
    assert by_name["_isMoveableInventory"][1] == "Experimental: Set only"
    assert by_name["_key"][1] == "Locked: row identity"


def test_links_open_their_rows_with_breadcrumbs_back_and_forward(studio):
    studio.open_row("skill", 3)
    parent = next(i for i, link in enumerate(studio._links) if link is not None and link.relation.field == "_parentSkill")

    assert "Skills 2" in studio.values.item(parent, 3).text()
    assert studio.follow_link(parent) and studio.current_row().key == 2
    parent = next(i for i, link in enumerate(studio._links) if link is not None and link.relation.field == "_parentSkill")
    assert studio.follow_link(parent) and studio.current_row().key == 1
    assert studio.breadcrumbs.text() == "Skills 3 (Skill_3)  >  Skills 2 (Skill_2)  >  Skills 1 (Skill_1)"

    assert studio.back() and studio.current_row().key == 2
    assert studio.back() and studio.current_row().key == 3
    assert not studio.back()
    assert studio.forward() and studio.current_row().key == 2
    assert studio.forward_button.isEnabled()
    # Row 1's parent is 0, which names no row: no link is offered.
    studio.open_row("skill", 1)
    assert all(link is None or link.relation.field != "_parentSkill" for link in studio._links)


def test_used_by_lists_the_rows_that_refer_to_this_one(studio):
    studio.open_row("skill", 1)

    studio.find_used_by()

    assert studio.used_by.rowCount() == 1
    assert [studio.used_by.item(0, c).text() for c in range(4)] == ["Skills", "2", "Skill_2", "_parentSkill"]
    assert studio.open_used_by(0) and studio.current_row().key == 2
    assert studio.service().used_by_ready("skill")
    reads = list(studio.calls.layers)
    studio.find_used_by()  # the index is kept for this game: no table is read again for it
    assert studio.calls.layers == reads
    assert studio.used_by.rowCount() == 1 and studio.used_by.item(0, 1).text() == "3"


def test_the_layer_drawer_shows_what_the_dlc_copy_changes(studio):
    studio.open_row("inventory", 2)

    assert studio.layer_badge.text().startswith("DLC_01 Override")
    diff = {studio.diff.item(r, 0).text(): (studio.diff.item(r, 1).text(), studio.diff.item(r, 2).text())
            for r in range(studio.diff.rowCount())}
    assert diff == {"_defaultSlotCount": ("50", "60")}
    studio.open_row("inventory", 1)
    assert studio.layer_badge.text() == "Base" and studio.diff.rowCount() == 0


def _formula(studio, *, target="_maxSlotCount", op="multiply", amount="2", maximum="400"):
    builder = studio.builder
    builder.mode.setCurrentIndex(builder.mode.findData("query"))
    condition = builder.add_condition({"field": "_maxSlotCount", "op": "lt", "value": 300})
    assert condition is not None
    builder.target.setCurrentIndex(builder.target.findData(target))
    builder.operation.setCurrentIndex(builder.operation.findData(op))
    builder.amount.setText(amount)
    builder.maximum.setText(maximum)


def test_the_dry_run_preview_shows_matches_and_clamped_values(studio):
    studio.open_table("inventory")
    _formula(studio)

    studio.preview_rule()

    summary = studio.builder.summary.text()
    assert "3 rows match" in summary and "2 values change" in summary and "2 are clamped" in summary
    assert "1 dlc only" in summary
    preview = studio.builder.preview
    assert preview.rowCount() == 2
    assert [preview.item(r, 3).text() for r in range(2)] == ["240", "240"]
    assert [preview.item(r, 4).text() for r in range(2)] == ["400", "400"]
    assert all(preview.item(r, 5).text() == "clamped" for r in range(2))
    assert studio.builder.preview.item(1, 1).text() == "Backpack"


def test_rules_build_a_recipe_that_saves_reopens_and_writes_a_mod(studio, tmp_path, monkeypatch):
    studio.open_table("inventory")
    _formula(studio)
    assert studio.add_rule() and studio.rule_list.count() == 1
    studio.recipe_title.setText("Bigger bags")

    studio.save_recipe()

    saved = json.loads((tmp_path / "recipe.cdpatch").read_text(encoding="utf-8"))
    assert saved["format"] == "cdmw_cdpatch_v1" and saved["title"] == "Bigger bags"
    assert saved["rules"][0]["operation"] == {"op": "multiply", "factor": 2, "max": 400}
    studio.remove_rule(0)
    assert studio.rules == []
    studio.open_recipe()
    assert len(studio.rules) == 1 and studio.recipe_title.text() == "Bigger bags"

    written = {}

    def fake_export(recipes, layers_by_table, *, parent, title, **_kwargs):
        written.update(recipes=recipes, tables=sorted(layers_by_table), parent=parent, title=title)
        return type("Export", (), {"result": type("Result", (), {"folder": parent / title})()})()

    import cdmw.services.cdpatch_service as cdpatch_service

    monkeypatch.setattr(cdpatch_service, "export_dmm_mod", fake_export)
    studio.write_mod()

    assert written["tables"] == ["inventory"] and written["title"] == "Bigger bags"
    assert written["recipes"][0].rules[0].target == "_maxSlotCount"
    assert "Wrote the DMM mod" in studio.message.text()


def test_rows_export_as_csv_and_json(studio, tmp_path):
    studio.open_table("inventory")
    studio.saved["path"] = str(tmp_path / "rows.csv")

    studio.export_rows("csv")

    lines = (tmp_path / "rows.csv").read_text(encoding="utf-8").splitlines()
    assert lines[0].startswith("key,string_key,name,layer,") and "_maxSlotCount" in lines[0]
    assert lines[1].startswith("1,Money,Coin Purse,Base,")
    studio.saved["path"] = str(tmp_path / "rows.json")
    studio.export_rows("json")
    document = json.loads((tmp_path / "rows.json").read_text(encoding="utf-8"))
    assert document["table"] == "inventory" and len(document["rows"]) == 4
    assert document["rows"][1]["layer"] == "DLC_01 Override"


def test_a_starter_template_fills_the_formula_for_its_table(studio):
    studio.open_table("skill")

    studio.apply_template("inventory_slots")

    assert studio.loaded.table == "inventory"
    builder = studio.builder
    assert builder.target.currentData() == "_maxSlotCount" and builder.operation.currentData() == "multiply"
    assert builder.amount.text() == "1.5" and builder.maximum.text() == "65535" and len(builder.conditions) == 1


def test_an_unknown_table_and_a_missing_row_are_reported(studio):
    studio.open_table("no_such_table")
    assert "no closed record schema" in studio.message.text()
    studio.open_row("inventory", 404)
    assert "has no row 404" in studio.message.text()
    studio.open_table("iteminfo")  # the synthetic game has no item table
    assert "no iteminfo table" in studio.message.text() and studio.loaded.table == "inventory"


def test_the_shell_opens_a_row_from_the_embedded_editor():
    from cdmw.services.game_table_edits import load_table_index
    from cdmw.ui.archive_browser.game_table_actions import (
        ArchiveGameTableActionsMixin,
        GameTableEditPanel,
    )

    app()
    panel = GameTableEditPanel()
    opened = []

    class Host(ArchiveGameTableActionsMixin):
        shell = type("Shell", (), {"open_game_tables": lambda _self, table, key: opened.append((table, key))})()

    Host()._attach_game_table_panel(panel)
    assert not panel.open_in_game_tables.isEnabled()
    panel.editor.set_index(load_table_index("inventory", inventory_layers()))
    assert panel.open_in_game_tables.isEnabled()
    panel.editor.rows.selectRow(0)
    panel.open_in_game_tables.click()
    assert len(opened) == 1 and opened[0][0] == "inventory" and opened[0][1] is not None
    panel.deleteLater()


def test_the_loot_template_previews_an_owner_path_wildcard(studio):
    studio.apply_template("loot_scaling")

    builder = studio.builder
    assert studio.loaded.table == "dropsetinfo"
    assert builder.target.currentData() == ("DropInfoData", "*", "_percent")
    assert builder.conditions[0].field.currentData() == ("DropInfoData", "*", "_percent")
    studio.preview_rule()

    # Row 2048's only drop is already every time, so the "any drop below 1,000,000" condition skips it.
    assert "1 rows match" in builder.summary.text() and "2 values change" in builder.summary.text()
    assert [builder.preview.item(r, 4).text() for r in range(builder.preview.rowCount())] == ["1,000,000", "500,000"]
    assert studio.add_rule() and studio.recipe().rules[0].target == ("DropInfoData", "*", "_percent")


def test_recipe_ids_come_from_the_title_and_an_opened_recipe_keeps_its_own(studio, tmp_path):
    from cdmw.domain.game_tables.cdpatch_schema import loads_recipe

    studio.recipe_title.setText("Bigger Bags & Loot!")
    assert studio.recipe_id() == "bigger-bags-loot"
    source = {"format": "cdmw_cdpatch_v1", "id": "nexus-loot-pack", "title": "Loot pack", "author": "Someone",
              "version": "2.1.0", "authored_game_build": "1.0.0.3732",
              "rules": [{"id": "a7", "table": "inventory", "selector": {"kind": "row", "key": 1},
                         "target": "_maxSlotCount", "operation": {"op": "set", "value": 300}}],
              "dmm_appends": [{"id": "g1", "file": "itemgroupinfo.pabgb",
                               "intent": {"op": "array_append", "key": 4, "field": "item_info_list", "new": 1001295}}]}
    (tmp_path / "recipe.cdpatch").write_text(json.dumps(source), encoding="utf-8")

    studio.open_recipe()
    studio.open_table("inventory")
    _formula(studio)
    assert studio.add_rule()
    studio.saved["path"] = str(tmp_path / "again.cdpatch")
    studio.save_recipe()

    saved = loads_recipe((tmp_path / "again.cdpatch").read_bytes())
    assert (saved.id, saved.author, saved.version, saved.authored_game_build) == (
        "nexus-loot-pack", "Someone", "2.1.0", "1.0.0.3732")
    assert [rule.id for rule in saved.rules] == ["a7", "r2"] and saved.dmm_appends[0].id == "g1"
    studio.remove_rule(0)
    assert [rule["id"] for rule in studio.rules] == ["r2"]


def test_writing_over_an_earlier_mod_asks_to_replace_it(studio, tmp_path, monkeypatch):
    import cdmw.services.cdpatch_service as cdpatch_service
    from cdmw.services.game_table_edits import GENERATOR

    studio.open_table("inventory")
    _formula(studio)
    studio.add_rule()
    studio.recipe_title.setText("Bigger bags")
    earlier = tmp_path / "mods" / "Bigger bags"
    earlier.mkdir(parents=True)
    (earlier / "manifest.json").write_text(json.dumps({"generator": GENERATOR}), encoding="utf-8")
    questions, written = [], []
    studio.confirm = lambda text: questions.append(text) or False
    monkeypatch.setattr(cdpatch_service, "export_dmm_mod", lambda *args, **kwargs: written.append(1))

    studio.write_mod()

    assert questions and questions[0].startswith("Replace the mod Bigger bags") and written == []
    (earlier / "manifest.json").write_text("{}", encoding="utf-8")
    studio.write_mod()
    assert "did not write it" in studio.message.text() and len(questions) == 1 and written == []


def test_a_row_with_very_many_values_lists_only_the_first_ones(studio, monkeypatch):
    import cdmw.ui.game_tables.studio as studio_module

    monkeypatch.setattr(studio_module, "VALUES_LIMIT", 5)
    studio.open_row("inventory", 1)

    assert studio.values.rowCount() == 5 and len(studio._links) == 5
    assert "Showing the first 5 of" in studio.message.text()


def test_editable_filter_bridge_to_formula_and_recipe_badge(studio):
    # Default filters table dropdown to editable tables only; unchecking reveals browse-only tables too.
    assert studio.editable_only_checkbox.isChecked()
    editable_count = studio.table_combo.count()
    studio.editable_only_checkbox.setChecked(False)
    all_count = studio.table_combo.count()
    assert all_count > editable_count
    studio.editable_only_checkbox.setChecked(True)

    studio.open_row("inventory", 1)
    assert "Editable table" in studio.table_mode_label.text()
    row_index = next(
        r for r in range(studio.values.rowCount())
        if studio.values.item(r, 0).text().endswith("(_maxSlotCount)")
    )
    studio.values.selectRow(row_index)
    assert studio.edit_in_formula_button.isEnabled()
    studio.edit_in_formula_button.click()
    assert studio.pages.currentWidget() is studio.builder
    assert studio.builder.target.currentData() == "_maxSlotCount"
    assert studio.builder.mode.currentData() == "row"

    studio.builder.operation.setCurrentIndex(studio.builder.operation.findData("set"))
    studio.builder.amount.setText("300")
    assert studio.add_rule()
    assert studio.pages.tabText(studio._recipe_tab_index) == "Recipe (1)"
    studio.clear_rules_button.click()
    assert studio.rules == [] and studio.pages.tabText(studio._recipe_tab_index) == "Recipe"
