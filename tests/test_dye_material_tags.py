"""Existing equipment dye tags, independent of the RGB-to-slot mapping."""
from dataclasses import replace

import pytest

from cdmw.core.dye_material_tags import DYE_TABLE, MATERIALS, change_material_tags, material_tags
from cdmw.core.partprefab_dye_table import (
    DyeMaterialBinding, DyeSubmesh, PrefabDyeRow, encode_prefab_dye_row, parse_prefab_dye_table,
)
from cdmw.core.static_table_records import TableFieldEdit
from cdmw.core.structured_binary_editor import encode_staticinfo_3840_header
from cdmw.domain.game_tables.value_codec import bulk_field_choices
from cdmw.services.game_table_edits import (
    TableEditError, TableLayer, build_cdpatch_manifest_extra, compose_table_edits, composed_files,
    load_table_index, read_table_edit_mod, write_table_edit_mod,
)
from tests.compact_item_fixtures import table
from tests.test_game_table_edits import ROOT, accelerator


def armor(name="test_armor", generation="indexed", index=62):
    flags = bytes([0, 1] * 6)
    parts = (
        DyeSubmesh("belt", (7, 0, -1), DyeMaterialBinding(("cloth", "leather", "metal"), flags),
                    (DyeMaterialBinding(("metal", "", ""), flags[::-1], 19),)),
        DyeSubmesh("inner strap", (3, 7, 9), DyeMaterialBinding(("", "cloth", "fur"), bytes(12))),
    )
    row = PrefabDyeRow(0, "", False, parts, "", generation, index if generation == "indexed" else 0)
    return row.for_model(f"character/model/armor/{name}.pac")


def dye_layer(*rows, suffix=""):
    entries = []
    body = b""
    for row in rows:
        raw = encode_prefab_dye_row(row)
        entries.append((row.key.to_bytes(4, "little"), row.string_key, len(body), len(raw)))
        body += raw
    if rows[0].generation == "indexed":
        header = encode_staticinfo_3840_header(2, entries)
    else:
        body, header = table([(r.key, encode_prefab_dye_row(r)) for r in rows], width=4)
    return TableLayer(DYE_TABLE + suffix, header, body)


def edit(row, position, choice):
    return TableFieldEdit(DYE_TABLE, row.key, tuple(material_tags(row))[position].target, MATERIALS.index(choice))


@pytest.mark.parametrize("generation", ["compact", "indexed"])
def test_same_slot_separate_parts_and_property_overrides_survive_growing_and_shrinking_rows(generation):
    a, b, c = (armor(name, generation, i) for i, name in enumerate(("a", "b", "c")))
    layer = dye_layer(a, b, c)
    index = load_table_index(DYE_TABLE, [layer])
    assert not index.refused and not bulk_field_choices(index)
    assert len(index.rows[0].values) == 4  # excludes empty, unfamiliar and inactive tags
    assert [v.value for v in index.rows[0].values] == [0, 1, 2, 0]
    assert "Property 19" in index.rows[0].values[2].label
    result = compose_table_edits(DYE_TABLE, [layer], [
        edit(a, 0, "leather"), edit(a, 2, "leather"), edit(b, 1, "metal")])
    pa, pb = a.submeshes[0], b.submeshes[0]
    expected_a = replace(pa, default=replace(pa.default, tags=("leather", "leather", "metal")),
                         overrides=(replace(pa.overrides[0], tags=("leather", "", "")),))
    expected_b = replace(pb, default=replace(pb.default, tags=("cloth", "metal", "metal")))
    assert len(result.body) == len(layer.body) + 2
    assert parse_prefab_dye_table(result.body, result.header) == (
        replace(a, submeshes=(expected_a, a.submeshes[1])),
        replace(b, submeshes=(expected_b, b.submeshes[1])), c)
    restored = compose_table_edits(DYE_TABLE, [result], [
        edit(a, 0, "cloth"), edit(a, 2, "metal"), edit(b, 1, "leather")])
    assert restored == layer


def test_effective_dlc_row_keeps_its_slots_and_the_original_base_directory_index():
    base = armor()
    dlc = replace(base, static_info_index=123, submeshes=(replace(base.submeshes[0], slots=(8, 11, -1)),))
    extra = armor("extra")
    layers = [dye_layer(base), dye_layer(dlc, extra, suffix=".dlc_01")]
    result = compose_table_edits(DYE_TABLE, layers, [edit(dlc, 0, "metal")])
    actual, = parse_prefab_dye_table(result.body, result.header)
    assert actual.static_info_index == base.static_info_index
    assert actual.submeshes[0].slots == (8, 11, -1)
    assert actual.submeshes[0].default.tags == ("metal", "leather", "metal")
    assert actual.submeshes[0].overrides == dlc.submeshes[0].overrides
    with pytest.raises(TableEditError, match="only in the DLC"):
        compose_table_edits(DYE_TABLE, layers, [edit(extra, 0, "metal")])
    with pytest.raises(TableEditError, match="active channel"):
        compose_table_edits(DYE_TABLE, layers, [edit(base, 0, "metal")])


def test_invalid_targets_stale_parts_and_unrecognized_values_are_refused():
    row = armor()
    request = edit(row, 0, "leather")
    for bad in (-1, 3, 1.0, False, "cloth"):
        with pytest.raises(TableEditError, match="cloth, leather or metal"):
            compose_table_edits(DYE_TABLE, [dye_layer(row)], [replace(request, value=bad)])
    for changed in (replace(row, submeshes=row.submeshes[::-1]),
                    replace(row, submeshes=(replace(row.submeshes[0], name="another"),))):
        with pytest.raises(TableEditError, match="active channel"):
            compose_table_edits(DYE_TABLE, [dye_layer(changed)], [request])
    with pytest.raises(TableEditError):
        compose_table_edits(DYE_TABLE, [dye_layer(row)], [replace(request, target=("_subMeshList", 0, "_dyeSlotNo"))],
                            experimental=True)
    with pytest.raises(TableEditError, match="Missing dye row"):
        compose_table_edits(DYE_TABLE, [dye_layer(row)], [replace(request, key=1)])
    with pytest.raises(ValueError, match="active channel"):
        change_material_tags(row, {request.target[:-1] + ("_tag[2]",): 2})


def test_recipes_require_an_exact_set_and_cannot_retarget_a_changed_slot():
    from cdmw.domain.game_tables.cdpatch_schema import Operation, Recipe, Rule, Selector
    from cdmw.services.cdpatch_service import build_cdpatch

    row = armor()
    request = edit(row, 0, "metal")
    rule = Rule("belt", DYE_TABLE, Selector("row", key=row.key), request.target, Operation("set", value=2))

    def build(candidate, source=row):
        return build_cdpatch((Recipe("test", (candidate,)),), {DYE_TABLE: [dye_layer(source)]})

    assert build(rule).edits == (request,)
    assert build(replace(rule, operation=Operation("add", amount=1))).blocked
    assert build(replace(rule, selector=Selector("query"))).blocked
    assert build(replace(rule, target=("_subMeshList", "*", *rule.target[2:]))).blocked
    assert build(rule, replace(row, submeshes=(replace(row.submeshes[0], slots=(0, 7, -1)),))).blocked


def test_corrupt_effective_row_cannot_fall_back_to_the_base_materials():
    row = armor()
    base = dye_layer(row)
    dlc = dye_layer(row, suffix=".dlc_01")
    # Keep the byte count but break the relationship between the PAC path and row key.
    corrupt = replace(dlc, body=dlc.body.replace(b"test_armor.pac", b"else_armor.pac"))
    index = load_table_index(DYE_TABLE, [base, corrupt])
    assert index.refused == 1 and index.rows == ()
    with pytest.raises(TableEditError, match="model path"):
        compose_table_edits(DYE_TABLE, [base, corrupt], [edit(row, 1, "metal")])


def test_an_explicit_scalar_edit_survives_a_resized_tag_with_no_other_changes():
    a, b = armor(), armor("other", index=63)
    source = dye_layer(a, b)
    changes = [edit(a, 0, "leather"), TableFieldEdit(DYE_TABLE, b.key, "_isBlocked", 1)]
    result = compose_table_edits(DYE_TABLE, [source], changes, experimental=True)
    assert parse_prefab_dye_table(result.body, result.header) == (
        change_material_tags(a, {changes[0].target: 1}), replace(b, blocked=True))


def test_dmm_archive_and_reopened_recipe_match_the_composed_table(tmp_path, monkeypatch, accelerator):
    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.core.archive_format import parse_archive_pamt
    from cdmw.models import ArchiveEntry

    monkeypatch.setenv("CDMW_TEMP_CACHE_ROOT", str(tmp_path / "cache"))
    package = tmp_path / "game" / "0008"
    package.mkdir(parents=True)

    def store(name, data):
        paz = package / f"{name}.paz"
        paz.write_bytes(data)
        return ArchiveEntry(ROOT + DYE_TABLE + ".staticinfo" + name, package / "0.pamt", paz,
                            0, len(data), len(data), 0, 0)

    row = armor()
    layer = dye_layer(row, armor("other", index=63))
    layer = replace(layer, source=(store("header", layer.header), store("body", layer.body)))
    changes = [edit(row, 0, "leather"), edit(row, 3, "leather")]
    result = compose_table_edits(DYE_TABLE, [layer], changes)
    extra = build_cdpatch_manifest_extra(changes, {DYE_TABLE: [layer]}, title="Materials")
    assert extra["cdpatch_recipes"]
    written = write_table_edit_mod(composed_files(result), parent=tmp_path / "mods", title="Materials",
                                   edits=changes, manifest_extra=extra)
    packaged = {entry.path: read_archive_entry_data(entry)[0]
                for entry in parse_archive_pamt(written.folder / "0036" / "0.pamt")}
    assert packaged == {key: data for key, (_, data) in composed_files(result).items()}
    assert " = leather" in (written.folder / "README.txt").read_text(encoding="utf-8")
    assert set(read_table_edit_mod(written.folder).edits) == set(changes)
    reopened = read_table_edit_mod(written.folder, layers_loader=lambda _: {DYE_TABLE: [layer]})
    assert set(reopened.edits) == set(changes) and not reopened.experimental
    assert compose_table_edits(DYE_TABLE, [layer], reopened.edits) == result


@pytest.mark.real_game
def test_installed_materials_roundtrip_without_slot_changes():
    from tools.new_item_corpus import read_table

    pair = read_table(DYE_TABLE)
    layer = TableLayer(DYE_TABLE, pair.header, pair.payload)
    rows = parse_prefab_dye_table(layer.body, layer.header)
    index = load_table_index(DYE_TABLE, [layer])
    assert not index.refused and len(index.rows) == len(rows)
    total = 0
    # Exercise every eligible binding in memory, including every property override.
    for row in rows:
        tags = tuple(material_tags(row))
        total += len(tags)
        edits = {t.target: (t.value + 1) % len(MATERIALS) for t in tags}
        changed = change_material_tags(row, edits)
        assert [p.slots for p in changed.submeshes] == [p.slots for p in row.submeshes]
        assert {t.target: t.value for t in material_tags(changed)} == edits
        assert encode_prefab_dye_row(changed)
        assert change_material_tags(changed, {t.target: t.value for t in tags}) == row
    assert total == sum(len(r.values) for r in index.rows) > 0
