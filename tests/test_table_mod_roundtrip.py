"""Native table archive round trips and the two compatibility-mod handoffs."""

from dataclasses import replace
import json

import pytest

from cdmw.core.archive_extraction import read_archive_entry_data
from cdmw.core.archive_format import parse_archive_pamt
from cdmw.core.static_table_records import TableFieldEdit, decode_static_table
from cdmw.models import ArchiveEntry
from cdmw.services import cdpatch_service as cdpatch, game_table_edits as tables
from cdmw.services import dmm_conflict_service as conflicts, dmm_inventory_service as inventory_service
from tests.compact_item_fixtures import stock, table
from tests.test_game_table_edits import ROOT, accelerator  # noqa: F401
from tests.test_ship_parts_projects import _export, _mod, fx, game  # noqa: F401
from tests.test_static_table_records import inventory_row


def inventory(names, root):
    root.mkdir(parents=True)
    body, header = table([(key, inventory_row(key, name, 20, 240)) for key, name in names.items()], width=2)
    entries = []
    for i, (name, data) in enumerate([("header", header), ("body", body)]):
        path = root / f"{i}.paz"
        path.write_bytes(data)
        entries.append(ArchiveEntry(ROOT + "inventory.staticinfo" + name, root / "0.pamt", path,
                                    0, len(data), len(data), 0, i))
    return tables.TableLayer("inventory", header, body, tuple(entries))


def open_and_save(mod, source, monkeypatch, change=None):
    """Run the actual Open Existing Mod and Write DMM Mod callbacks with synthetic user choices."""
    from PySide6.QtWidgets import QApplication
    from cdmw.ui.archive_browser import game_table_actions as ui
    from cdmw.ui.archive_browser import shell_idle
    from cdmw.ui.new_item import dmm_send_ui
    from cdmw.services import dmm_send, settings_service
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(settings_service, "resolve_settings_file_path", lambda: mod.parent.parent / "settings.ini")
    monkeypatch.setattr(dmm_send, "find_dmm", lambda *a, **k: None)
    monkeypatch.setattr(dmm_send_ui, "choose_dmm_mods_folder", lambda *a, **k: mod.parent)
    monkeypatch.setattr(ui.QFileDialog, "getExistingDirectory", lambda *a, **k: str(mod))
    monkeypatch.setattr(ui.QMessageBox, "question", lambda *a, **k: ui.QMessageBox.Yes)
    monkeypatch.setattr(ui.QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr(ui.QMessageBox, "warning", lambda *a, **k: pytest.fail(str(a[2])))
    monkeypatch.setattr(ui, "archive_table_layers", lambda root, table, **kw: source[table])

    monkeypatch.setattr(ui, "load_table_display_names", lambda *a, **k: {})
    monkeypatch.setattr(shell_idle, "run_task_when_shell_idle",
                        lambda shell, owner, **kw: shell._run_utility_task(**kw))

    class Browser(ui.ArchiveGameTableActionsMixin):
        def __init__(self):
            self.shell = self
            self.results = []

        def _game_table_root(self):
            return ""

        def _background_task_active(self):
            return False

        def _run_utility_task(self, *, task, on_complete, **kw):
            result = task(lambda text: None, None)
            self.results.append(result)
            on_complete(result)

        def set_status_message(self, *args, **kw):
            pass

    browser = Browser()
    panel = ui.GameTableEditDialog()
    try:
        browser._open_existing_game_table_mod(panel)
        if change:
            panel.editor.set_edits([change])
        assert panel.write.isEnabled()
        browser._write_game_table_mod(panel)
        result = browser.results[-1]
        assert isinstance(result, tables.TableModResult) and result.replaced and result.folder == mod
    finally:
        panel.deleteLater()
        app.processEvents()


def test_reopening_after_a_game_patch_preserves_the_named_row(tmp_path, monkeypatch, accelerator):
    old = {"inventory": [inventory({1: "Money", 2: "Character"}, tmp_path / "old" / "0008")]}
    new = {"inventory": [inventory({1: "Character", 2: "Money"}, tmp_path / "new" / "0008")]}
    edit = TableFieldEdit("inventory", 1, "_maxSlotCount", 500)
    extra = tables.build_cdpatch_manifest_extra([edit], old, title="Bags", row_names={("inventory", 1): "Money"})
    initial = tables.compose_table_edits("inventory", old["inventory"], [edit])
    mod = tables.write_table_edit_mod(tables.composed_files(initial), parent=tmp_path / "mods",
                                      title="Bags", edits=[edit], manifest_extra=extra).folder
    manifest = json.loads((mod / "manifest.json").read_text(encoding="utf-8"))
    # The embedded recipe correctly remaps Money to key 2.
    built = cdpatch.build_cdpatch(cdpatch.manifest_recipes(manifest), new)
    assert not built.blocked and built.edits[0].key == 2
    open_and_save(mod, new, monkeypatch)
    archive = parse_archive_pamt(mod / manifest["archive_group"] / "0.pamt")
    output = {entry.path.rsplit(".", 1)[1]: read_archive_entry_data(entry)[0] for entry in archive}
    records = decode_static_table("inventory", output["staticinfoheader"], output["staticinfobody"]).records
    actual = {r.name: r.field("_maxSlotCount").value for r in records}
    assert actual == {"Money": 500, "Character": 240}


@pytest.mark.parametrize("names", [{1: "Character"}, {1: "Character", 2: "Money", 3: "Money"}])
def test_unresolved_names_block_open_but_numeric_legacy_mods_still_load(tmp_path, names):
    edit = TableFieldEdit("inventory", 1, "_maxSlotCount", 500)
    source = {"inventory": [inventory({1: "Money"}, tmp_path / "old")]}
    new = {"inventory": [inventory(names, tmp_path / "new")]}
    extra = tables.build_cdpatch_manifest_extra([edit], source, title="Bags", row_names={("inventory", 1): "Money"})
    numeric = {"table_edits": [dict(table=edit.table, key=edit.key, target=edit.target, value=edit.value)]}
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({**numeric, **extra}), encoding="utf-8")
    with pytest.raises(tables.TableEditError, match="Money"):
        tables.read_table_edit_mod(tmp_path, layers_loader=lambda names: new)
    manifest.write_text(json.dumps(numeric), encoding="utf-8")
    assert tables.read_table_edit_mod(tmp_path, layers_loader=lambda names: new).edits == (edit,)


def test_group_and_shop_registrations_survive_repeat_saves_and_new_edits(tmp_path, monkeypatch, accelerator):
    from cdmw.core.dmm_item_fields import stock_value
    from cdmw.domain.game_tables.cdpatch_schema import DmmAppend
    from cdmw.services.dmm_mod_base import OPERATIONS_FILE, read_operations
    from tests.test_cdpatch_integration import quest

    source = {"inventory": [inventory({1: "Money", 2: "Character"}, tmp_path / "game" / "0008")]}
    group = DmmAppend("g", "itemgroupinfo.pabgb",
                      {"op": "array_append", "key": 4, "field": "item_info_list", "new": 1001295})
    shop = DmmAppend("s", "storeinfo.pabgb",
                     {"op": "array_append", "key": 8, "field": "stock_data_list", "new": stock_value(stock(8, 1001295))})
    low = replace(quest(300, key=1, recipe_id="low", name="Money"), dmm_appends=(group,))
    high = replace(quest(400, key=1, recipe_id="high", name="Money"), dmm_appends=(shop,))
    recipes = [high, low]
    mod = cdpatch.export_dmm_mod(recipes, source, parent=tmp_path / "mods", title="Bags",
                                 priority=("low", "high")).result.folder
    registrations = read_operations(mod)
    assert len(registrations) == 2
    original = cdpatch.manifest_recipes(mod)
    open_and_save(mod, source, monkeypatch)
    assert read_operations(mod) == registrations
    assert cdpatch.manifest_recipes(mod) == original
    assert cdpatch.manifest_build(mod)["settings"]["priority"] == ["low", "high"]

    change = TableFieldEdit("inventory", 1, "_maxSlotCount", 500)
    open_and_save(mod, source, monkeypatch, change)
    open_and_save(mod, source, monkeypatch)
    assert read_operations(mod) == registrations
    assert tables.read_table_edit_mod(mod, layers_loader=lambda names: source).edits == (change,)
    # A manually modified extra registration cannot silently disappear.
    path = mod / OPERATIONS_FILE
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["targets"] = doc["targets"][:1]
    path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(tables.TableEditError, match="registrations"):
        tables.read_table_edit_mod(mod, layers_loader=lambda names: source)


def merge_in_inspector(mods, root, kind, monkeypatch, title=None, parent=None):
    from PySide6.QtWidgets import QApplication
    from cdmw.ui.tools import conflict_inspector_page as ui

    app = QApplication.instance() or QApplication([])
    parent = parent or mods[0].folder.parent
    scan = conflicts.scan_conflicts(inventory_service.DmmInventory(root, None, parent, mods=tuple(mods)))
    finding = next(f for f in conflicts.analyze_semantics(scan).findings if f.kind == kind)
    handoff, = conflicts.handoffs(finding, scan)
    assert len(handoff.targets) == 2
    page = ui.ConflictInspectorPage(get_game_root=lambda: str(root))
    page.scan = scan
    monkeypatch.setattr(ui.QFileDialog, "getExistingDirectory", lambda *a, **k: str(parent))
    monkeypatch.setattr(ui.QInputDialog, "getText", lambda *a, **k: (title or k["text"], True))
    monkeypatch.setattr(page.jobs, "start", lambda name, fn, **kw: fn(None, lambda message: None))
    try:
        if kind == "ship_recipe_merge":
            page.merge_ship_recipes(handoff)
        else:
            page.merge_recipes(handoff)
    finally:
        page.request_shutdown()
        page.deleteLater()
        app.processEvents()


def test_recipe_merge_writes_a_new_mod_and_never_uses_an_input(tmp_path, monkeypatch, accelerator):
    parent = tmp_path / "mods"
    root = tmp_path / "game"
    source = {"inventory": [inventory({1: "Money", 2: "Character"}, root / "0008")]}
    mods = []
    for key, name, title in [(1, "Money", "Merged table recipes"), (2, "Character", "Character_expansion")]:
        edit = TableFieldEdit("inventory", key, "_maxSlotCount", 500)
        extra = tables.build_cdpatch_manifest_extra([edit], source, title=title, row_names={("inventory", key): name})
        layer = tables.compose_table_edits("inventory", source["inventory"], [edit])
        mod = tables.write_table_edit_mod(tables.composed_files(layer), parent=parent, title=title, edits=[edit],
                                          manifest_extra=extra).folder
        manifest = json.loads((mod / "manifest.json").read_text(encoding="utf-8"))
        files = inventory_service.packed_mod_files(mod)
        mods.append(inventory_service.InventoryMod(title, title, mod, True, key, files, True, False, manifest))
    notes = mods[0].folder / "author-notes.txt"
    notes.write_bytes(b"only copy")
    monkeypatch.setattr(cdpatch, "game_table_layers", lambda *a, **k: source)
    for title in (None, "Character:expansion"):
        with pytest.raises(cdpatch.CdpatchServiceError, match="already exists"):
            merge_in_inspector(mods, root, "cdpatch_merge", monkeypatch, title=title)
    nested = mods[0].folder / "Nested"
    with pytest.raises(ValueError, match="overlaps"):
        merge_in_inspector(mods, root, "cdpatch_merge", monkeypatch, parent=nested)
    assert not nested.exists() and notes.read_bytes() == b"only copy"
    merge_in_inspector(mods, root, "cdpatch_merge", monkeypatch, title="Both bags")
    assert len(cdpatch.manifest_recipes(parent / "Both bags")) == 2


def test_new_table_mod_cannot_replace_a_mod_created_while_staging(tmp_path, accelerator):
    source = [inventory({1: "Money", 2: "Character"}, tmp_path / "game" / "0008")]
    edit = TableFieldEdit("inventory", 1, "_maxSlotCount", 500)
    layer = tables.compose_table_edits("inventory", source, [edit])
    target = tmp_path / "mods" / "Merged"

    def create_another_mod(_stage):
        target.mkdir()
        (target / "manifest.json").write_text(json.dumps({"generator": tables.GENERATOR}), encoding="utf-8")
        (target / "notes.txt").write_bytes(b"only copy")

    with pytest.raises(FileExistsError):
        tables.write_table_edit_mod(tables.composed_files(layer), parent=target.parent, title=target.name,
                                    edits=[edit], require_new=True, stage_hook=create_another_mod)
    assert (target / "notes.txt").read_bytes() == b"only copy"


def test_ship_handoff_merges_both_edits_and_rejects_input_collisions(tmp_path, game, monkeypatch):
    from cdmw.domain.ship_parts.recipe import PriceEdit, ShipPartEdit, ShipRecipe, StatEdit
    from cdmw.services import ship_parts_service as ships

    first = _export(game, tmp_path, ShipRecipe(overrides=(
        ShipPartEdit(item_key=fx.SAIL, prices=(PriceEdit(1, 5),)),)), "Cheap Sail")
    second = _export(game, tmp_path, ShipRecipe(overrides=(
        ShipPartEdit(item_key=fx.SAIL, stats=(StatEdit(0, 1000002, 7),)),)), "Fast Sail")
    mods = (_mod(first), replace(_mod(second), order=1))
    notes = first.folder / "author-notes.txt"
    notes.write_bytes(b"only copy")
    source = game.source()
    monkeypatch.setattr(ships, "open_ship_catalog", lambda *a, **k: (source, ships.load_ship_catalog(source)))
    root = tmp_path / "game"
    with pytest.raises(ships.ShipPartsError, match="already exists"):
        merge_in_inspector(mods, root, "ship_recipe_merge", monkeypatch, title="Cheap Sail")
    with pytest.raises(ValueError, match="overlaps"):
        merge_in_inspector(mods, root, "ship_recipe_merge", monkeypatch, parent=second.folder)
    merge_in_inspector(mods, root, "ship_recipe_merge", monkeypatch)
    output = first.folder.parent / "Merged ship parts"
    recipe, _ = ships.read_ship_mod(output)
    sail = recipe.override(fx.SAIL)
    assert sail.prices[0].price == 5 and sail.stats[0].value == 7
    assert fx.tables_path("iteminfo.dlc_01") in inventory_service.packed_mod_files(output)
    assert notes.read_bytes() == b"only copy"
