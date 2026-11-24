"""`.cdpatch` service: active-layer views, byte-exact composition, manifest recipes, rebase."""

import json
from dataclasses import replace

import pytest

from cdmw.core.static_table_records import decode_static_table
from cdmw.domain.game_tables.cdpatch_schema import Operation, parse_recipe
from cdmw.services import cdpatch_service as service
from cdmw.services.game_table_edits import TableLayer
from tests.compact_item_fixtures import table
from tests.test_game_table_edits import (  # noqa: F401  (accelerator is a fixture)
    ROOT,
    accelerator,
    layers,
)
from tests.test_static_table_records import inventory_row


def recipe(recipe_id="bigger-bags", rules=None, **extra):
    rules = rules if rules is not None else [
        {"id": "r1", "table": "inventory", "selector": {"kind": "query", "where": [
            {"field": "_maxSlotCount", "op": "lt", "value": 300}]},
         "target": "_maxSlotCount", "operation": {"op": "multiply", "factor": 2, "max": 600}}]
    return parse_recipe({"format": "cdmw_cdpatch_v1", "id": recipe_id, "title": "Bigger bags", "rules": rules, **extra})


def test_a_view_takes_each_row_from_the_copy_the_game_reads_and_never_a_stale_copy():
    base, dlc = layers()
    broken_body, broken_header = table([(2, inventory_row(2, "Character", 60, 240) + bytes(8)),
                                        (9, inventory_row(9, "DlcHouse", 10, 99))], width=2)

    good = service.table_view("inventory", [base, dlc])
    stale = service.table_view("inventory", [base, TableLayer("inventory.dlc_01", broken_header, broken_body)])

    assert [(r.key, r.layer, r.in_base) for r in good.rows] == [
        (1, "inventory", True), (2, "inventory.dlc_01", True), (3, "inventory", True), (9, "inventory.dlc_01", False)]
    # The DLC's row 2 cannot be read: the base row must not stand in for the copy the game loads.
    assert [r.key for r in stale.rows] == [1, 3, 9] and stale.refused == (2,)


def test_a_build_composes_into_the_base_copy_and_changes_no_byte_outside_the_edited_values():
    source = {"inventory": layers()}

    build = service.build_cdpatch([recipe()], source)
    composed = service.compose_build(build, source)["inventory"]

    assert not build.blocked and {(e.key, e.target, e.value) for e in build.edits} == {
        (1, "_maxSlotCount", 480), (2, "_maxSlotCount", 480)}
    base = source["inventory"][0]
    rows = {r.key: r for r in decode_static_table("inventory", composed.header, composed.body).records}
    before = {r.key: r for r in decode_static_table("inventory", base.header, base.body).records}
    assert rows[1].field("_maxSlotCount").value == 480 and rows[3].field("_maxSlotCount").value == 300
    # Row 2 carries the DLC's version (60 starting slots), edited.
    assert (rows[2].field("_defaultSlotCount").value, rows[2].field("_maxSlotCount").value) == (60, 480)
    span = rows[1].field("_maxSlotCount")
    old, new = base.body[before[1].start:before[1].end], composed.body[rows[1].start:rows[1].end]
    changed = [i for i, (a, b) in enumerate(zip(old, new)) if a != b]
    assert changed and all(span.start - rows[1].start <= i < span.end - rows[1].start for i in changed)
    assert composed.body[rows[3].start:rows[3].end] == base.body[before[3].start:before[3].end]


def test_conflicting_or_incompatible_recipes_are_not_composed():
    source = {"inventory": layers()}
    other = recipe("other", [{"id": "r1", "table": "inventory", "selector": {"kind": "row", "key": 1},
                              "target": "_maxSlotCount", "operation": {"op": "set", "value": 250}}])

    build = service.build_cdpatch([recipe(), other], source)

    assert build.blocked and "set and relative" in build.problems()[0]
    with pytest.raises(service.CdpatchServiceError, match="cannot be combined"):
        service.compose_build(build, source)
    missing = service.build_cdpatch([recipe("skills", [{"id": "s", "table": "skill", "selector": {"kind": "row", "key": 1},
                                                        "target": "_maxLevel", "operation": {"op": "set", "value": 3}}])],
                                    source)
    assert missing.blocked and missing.health == "incompatible"


def test_rebase_pins_a_recipe_and_classifies_it_after_a_patch():
    source = {"inventory": layers()}
    pinned = service.pin_recipe(recipe(), source)
    assert pinned.rules[0].expected_before == {1: 240, 2: 240}

    same = service.rebase_cdpatch(pinned, source)
    assert same.health == "verified_healthy" and not same.changed

    _base, dlc = layers()
    body, header = table([(1, inventory_row(1, "Money", 20, 250)), (2, inventory_row(2, "Character", 50, 240)),
                          (3, inventory_row(3, "Quest", 300, 300))], width=2)
    patched = {"inventory": [TableLayer("inventory", header, body), dlc]}
    moved = service.rebase_cdpatch(pinned, patched)
    assert moved.health == "auto_rebasable" and moved.changed
    assert moved.recipe.rules[0].expected_before == {1: 250, 2: 240}
    assert service.rebase_cdpatch(moved.recipe, patched).health == "verified_healthy"

    fixed = replace(pinned, rules=(replace(pinned.rules[0], operation=Operation("set", value=400)),))
    assert service.rebase_cdpatch(fixed, source).health == "verified_healthy"
    assert service.rebase_cdpatch(fixed, patched).health == "needs_review"
    assert service.rebase_cdpatch(pinned, {}).health == "incompatible"


def test_recipe_files_round_trip_and_refuse_what_is_not_a_recipe(tmp_path):
    path = service.write_recipe(tmp_path / "bags", recipe())

    assert path.name == "bags.cdpatch" and service.read_recipe(path) == recipe()
    (tmp_path / "big.cdpatch").write_bytes(b" " * (5 * 1024 * 1024))
    with pytest.raises(service.CdpatchServiceError, match="larger than"):
        service.read_recipe(tmp_path / "big.cdpatch")
    with pytest.raises(service.CdpatchServiceError, match="not a recipe file"):
        service.read_recipe(tmp_path)


def test_the_export_embeds_the_recipes_and_writes_delegated_appends(tmp_path, monkeypatch):
    """Without the native accelerator: the writer is replaced by one that records its inputs."""

    captured = {}

    def fake_writer(files, *, parent, title, edits, manifest_extra, stage_hook, **_kwargs):
        stage = tmp_path / "stage"
        stage.mkdir()
        stage_hook(stage)
        captured.update(files=files, edits=edits, manifest=manifest_extra, stage=stage)
        return service.TableModResult(parent / title, False, title, tuple(files))

    monkeypatch.setattr(service, "write_table_edit_mod", fake_writer)
    base, dlc = layers()
    entries = (_Entry(ROOT + "inventory.staticinfoheader"), _Entry(ROOT + "inventory.staticinfobody"))
    source = {"inventory": [TableLayer(base.stem, base.header, base.body, entries), dlc]}
    appended = recipe(dmm_appends=[{"id": "g1", "file": "itemgroupinfo.pabgb",
                                    "intent": {"op": "array_append", "key": 4, "field": "item_info_list", "new": 1001295}}])

    export = service.export_dmm_mod([appended], source, parent=tmp_path / "mods", title="Bigger bags")

    assert set(captured["files"]) == {ROOT + "inventory.staticinfoheader", ROOT + "inventory.staticinfobody"}
    manifest = captured["manifest"]
    assert manifest["cdpatch_build"]["values_changed"] == 2 and manifest["cdpatch_build"]["health"] == "auto_rebasable"
    # The embedded recipe is pinned to the values it was built against.
    assert service.manifest_recipes({"cdpatch_recipes": manifest["cdpatch_recipes"]}) == (
        service.pin_recipe(appended, source),)
    assert [copy["stem"] for copy in manifest["cdpatch_build"]["tables"]["inventory"]] == [
        "inventory", "inventory.dlc_01"]
    operations = json.loads((captured["stage"] / "CDMW items - shops and groups.json").read_text(encoding="utf-8"))
    assert operations["format"] == 3 and operations["targets"] == [
        {"file": "itemgroupinfo.pabgb", "intents": [{"op": "array_append", "key": 4, "field": "item_info_list",
                                                     "new": 1001295}]}]
    assert export.build.health == "auto_rebasable"


def test_manifest_recipes_refuse_a_broken_recipe(tmp_path):
    (tmp_path / "manifest.json").write_text(json.dumps({"cdpatch_recipes": [{"format": "cdmw_cdpatch_v1", "id": "x",
                                                                              "rules": [{"op": "eval"}]}]}),
                                            encoding="utf-8")

    with pytest.raises(service.CdpatchServiceError, match="Recipe 1 in the manifest is not valid"):
        service.manifest_recipes(tmp_path)
    (tmp_path / "manifest.json").write_text("{}", encoding="utf-8")
    assert service.manifest_recipes(tmp_path) == ()


def test_a_written_mod_carries_its_recipes_in_the_root_manifest(tmp_path, monkeypatch, accelerator):  # noqa: F811
    from cdmw.models import ArchiveEntry

    monkeypatch.setenv("CDMW_TEMP_CACHE_ROOT", str(tmp_path / "cache"))
    folder = tmp_path / "game" / "0008"
    folder.mkdir(parents=True)

    def stored(path, payload):
        paz = folder / f"{len(list(folder.glob('*.paz')))}.paz"
        paz.write_bytes(payload)
        return ArchiveEntry(path, folder / "0.pamt", paz, 0, len(payload), len(payload), 0, 0)

    base, dlc = layers()
    base = TableLayer(base.stem, base.header, base.body, (stored(ROOT + "inventory.staticinfoheader", base.header),
                                                          stored(ROOT + "inventory.staticinfobody", base.body)))

    export = service.export_dmm_mod([recipe()], {"inventory": [base, dlc]}, parent=tmp_path / "mods",
                                    title="Bigger bags")

    assert service.manifest_recipes(export.result.folder) == (service.pin_recipe(recipe(), {"inventory": [base, dlc]}),)
    manifest = json.loads((export.result.folder / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["generator"].endswith("game table editor") and len(manifest["table_edits"]) == 2


class _Entry:
    def __init__(self, path):
        self.path = path
