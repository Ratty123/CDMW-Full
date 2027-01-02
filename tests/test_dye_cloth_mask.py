"""A single DMM archive must preserve both the dye recipe and its reviewed material overrides."""

from dataclasses import replace
import json
import threading

import pytest

from cdmw.core.archive_extraction import read_archive_entry_data
from cdmw.core.archive_format import parse_archive_pamt
from cdmw.core.dye_cloth_mask import adjust_cloth_shading, cloth_mask_targets
from cdmw.core.dye_material_tags import DYE_TABLE
from cdmw.core.partprefab_dye_table import DyeMaterialBinding, DyeSubmesh
from cdmw.domain.cancellation import RunCancelled
from cdmw.domain.conflicts.dmm_conflict_rules import material_sidecar_path
from cdmw.models import ArchiveEntry
from cdmw.services import cdpatch_integration as recipes, game_table_edits as tables
from cdmw.services.dye_cloth_mask import prepare_cloth_shading
from tests.test_game_table_edits import ROOT, accelerator  # noqa: F401
from tests.test_dye_material_tags import armor, dye_layer, edit


def adjust(row, edits, payload):
    return adjust_cloth_shading(payload, cloth_mask_targets(row, edits))


def costume():
    tags = DyeMaterialBinding(("cloth", "cloth", "leather"), bytes(12))
    top = DyeSubmesh("top", (4, 6, 5), tags)
    trim = DyeSubmesh("trim", (4, 6, -1), tags)
    return replace(armor(), submeshes=(top, trim))


def wrapper(name, mask):
    return (
        f'<SkinnedMeshMaterialWrapper ItemID="12" _subMeshName="{name}">'
        '<Material Name="_resourceMaterial" _materialName="SkinnedMeshCloth_Ver2">'
        '<Vector Name="_parameters">'
        '<MaterialParameterTexture StringItemID="_colorBlendingMaskTexture" ItemID="1" '
        '_name="_colorBlendingMaskTexture" Index="0">'
        '<ResourceReferencePath_ITexture Name="_value" _path="character/texture/example_ma.dds"/>'
        '</MaterialParameterTexture>\r\n'
        '<MaterialParameterClothCategory StringItemID="_clothCategory" ItemID="2" '
        '_name="_clothCategory" _value="Velvet" Index="1"/>'
        '<MaterialParameterBitFlag32 StringItemID="_clothMaskBit" ItemID="3" '
        f'_name="_clothMaskBit" _value="{mask}" Index="2"/>'
        '</Vector></Material></SkinnedMeshMaterialWrapper>'
    )


def xml(top=1, trim=3):
    return ('\ufeff<ModelPropertyList>\r\n<ModelProperty Index="0">'
            + wrapper("top", top) + wrapper("trim", trim)
            + '</ModelProperty>\r\n</ModelPropertyList>').encode()


def changes(row, *requests):
    return {e.target: e.value for e in (edit(row, i, name) for i, name in requests)}


@pytest.mark.parametrize("new", ["metal", "leather"])
def test_shared_slot_clears_only_the_requested_rgb_bits_and_keeps_source_bytes(new):
    row = costume()
    data, result = adjust(row, changes(row, (0, new), (3, new)), xml())
    assert data == xml(0, 2)
    assert [(c.part, c.channels, c.before, c.after) for c in result] == [
        ("top", "R", 1, 0), ("trim", "R", 3, 2)]
    # Slot 4 is R. Changing only the trim leaves the top's shared tag alone.
    assert adjust(row, changes(row, (3, new)), xml())[0] == xml(1, 2)
    assert adjust(row, changes(row, (0, new), (1, new)), xml(15))[0] == xml(12)
    blue = replace(row, submeshes=(replace(row.submeshes[0], default=DyeMaterialBinding(
        ("cloth", "cloth", "cloth"), bytes(12))),))
    assert adjust(blue, changes(blue, (2, new)), xml(7))[0] == xml(3)


def test_no_guessing_from_the_material_name_missing_bit_or_reverse_conversion():
    row = costume()
    for payload in (xml(0), xml().replace(b"_clothMaskBit", b"_other"),
                    xml().replace(b"SkinnedMeshCloth_Ver2", b"SkinnedMeshStandard_Ver2"),
                    xml().replace(b"_colorBlendingMaskTexture", b"_other")):
        assert adjust(row, changes(row, (0, "metal")), payload) == (payload, ())
    assert adjust(row, changes(row, (2, "cloth"), (0, "cloth")), xml(7)) == (xml(7), ())
    assert adjust(row, changes(row, (2, "metal")), xml(7)) == (xml(7), ())


def test_ambiguous_malformed_and_stale_bindings_fail_closed():
    row = costume()
    selection = changes(row, (0, "metal"))
    for payload in (xml().replace(b'trim', b'top'), xml("bad"), xml(2**32),
                    xml().replace(b"</ModelPropertyList>", b'<ModelProperty Index="1"/></ModelPropertyList>'),
                    xml().replace(b'Index="0">', b'Index="2">', 1),
                    xml().replace(b'"top"', b'"missing"'), xml()[:-7]):
        with pytest.raises(ValueError):
            adjust(row, selection, payload)
    with pytest.raises(ValueError, match="active channel"):
        adjust(row, changes(armor(), (0, "metal")), xml())
    with pytest.raises(ValueError, match="overrides"):
        adjust(armor(), changes(armor(), (0, "leather")), xml())


def sample(tmp_path):
    row = costume()
    layer = dye_layer(row)
    path = material_sidecar_path(row.model_path)
    root = tmp_path / "game" / "0009"
    root.mkdir(parents=True)

    def store(name, data, index):
        file = root / f"{index}.paz"
        file.write_bytes(data)
        return ArchiveEntry(name, root / "0.pamt", file, 0, len(data), len(data), 0, index)

    prefix = ROOT + DYE_TABLE + ".staticinfo"
    layer = replace(layer, source=(store(prefix + "header", layer.header, 0), store(prefix + "body", layer.body, 1)))
    sidecar = store(path, xml(), 2)
    edits = (edit(row, 0, "metal"), edit(row, 3, "metal"))
    return row, layer, sidecar, edits


def test_exact_sidecar_and_model_only_no_basename_fallback_or_duplicate_sources(tmp_path):
    row, layer, sidecar, edits = sample(tmp_path)
    wrong = replace(sidecar, path=f"character/modelproperty/other/{sidecar.basename}")
    for files in ([wrong], [sidecar, sidecar]):
        with pytest.raises(ValueError, match="Expected one"):
            prepare_cloth_shading([layer], edits, files)
    with pytest.raises(ValueError, match="Reload"):
        prepare_cloth_shading([dye_layer(armor("other"))], edits, [sidecar])
    event = threading.Event()
    event.set()
    with pytest.raises(RunCancelled):
        prepare_cloth_shading([layer], edits, [sidecar], stop_event=event)
    plan, = prepare_cloth_shading([layer], edits, [sidecar, wrong])
    assert plan.payload == xml(0, 2)
    assert sidecar.paz_file.read_bytes() == xml()
    assert not prepare_cloth_shading([layer], [edit(row, 2, "cloth")], [])


def test_all_models_and_only_effective_dlc_channels_are_adjusted(tmp_path):
    row, _, sidecar, edits = sample(tmp_path)
    second = replace(row, static_info_index=63).for_model("character/model/armor/second.pac")
    other = replace(sidecar, path=material_sidecar_path(second.model_path))
    base = dye_layer(row, second)
    plans = prepare_cloth_shading([base], edits + (edit(second, 1, "metal"), edit(second, 4, "metal")),
                                  [sidecar, other])
    assert [(p.entry, p.payload) for p in plans] == [(sidecar, xml(0, 2)), (other, xml(1, 1))]
    old, trim = row.submeshes
    dlc = dye_layer(replace(row, submeshes=(replace(old, default=replace(old.default,
                   tags=("leather", "cloth", "leather"))), trim)), suffix=".dlc_01")
    plan, = prepare_cloth_shading([dlc, base], edits, [sidecar])
    assert plan.payload == xml(1, 2)


def contents(folder):
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    data = {item.path: read_archive_entry_data(item)[0]
            for item in parse_archive_pamt(folder / manifest["archive_group"] / "0.pamt")}
    assert set(manifest["overrides"]) == set(data) and manifest["file_count"] == len(data)
    return manifest, data


def test_one_archive_keeps_recipes_and_materials_through_reopen_and_cancel(tmp_path, monkeypatch, accelerator):
    monkeypatch.setenv("CDMW_TEMP_CACHE_ROOT", str(tmp_path / "cache"))
    row, layer, sidecar, edits = sample(tmp_path)
    layers = {DYE_TABLE: [layer]}
    files = tables.composed_files(tables.compose_table_edits(DYE_TABLE, [layer], edits))
    extra = tables.build_cdpatch_manifest_extra(edits, layers, title="Carmine")
    plans = prepare_cloth_shading([layer], edits, [sidecar])
    parent = tmp_path / "mods"

    def write(**kwargs):
        return tables.write_table_edit_mod(files, parent=parent, title="Carmine", edits=edits,
                                           manifest_extra=extra, **kwargs).folder

    folder = write(cloth_shading=plans)
    manifest, data = contents(folder)
    assert manifest["adjust_cloth_shading"] is True and manifest["cdpatch_recipes"]
    assert data == {**{k: v[1] for k, v in files.items()}, sidecar.path: xml(0, 2)}
    assert list(parent.iterdir()) == [folder]
    assert not list(folder.rglob("*.pac_xml"))
    for loader in (None, lambda _: layers):
        restored = tables.read_table_edit_mod(folder, layers_loader=loader)
        assert restored.adjust_cloth_shading and set(restored.edits) == set(edits)
    installed = recipes.read_installed_mod(folder)
    assert recipes.audit_mod(installed, layers, current_build="changed").tier == recipes.STALE_REVIEW_NEEDED
    assert not recipes.plan_rebase(installed, layers).can_apply
    with pytest.raises(ValueError, match="cloth shading"):
        recipes.merge_installed([installed], layers)
    event = threading.Event()
    with pytest.raises(RunCancelled):
        write(cloth_shading=plans, stage_hook=lambda stage: event.set(), stop_event=event)
    assert contents(folder) == (manifest, data)
    assert sidecar.paz_file.read_bytes() == xml()
    # Deliberately clearing the checkbox must remove the old companion on replacement.
    plain, table_data = contents(write())
    assert "adjust_cloth_shading" not in plain and sidecar.path not in table_data
    assert len(table_data) == 2 and not tables.read_table_edit_mod(folder).adjust_cloth_shading
    assert not list(tmp_path.glob(".cdmw-tables-*"))
    # A string such as "false" must never enable a new material override on reopen.
    plain["adjust_cloth_shading"] = "false"
    (folder / "manifest.json").write_text(json.dumps(plain), encoding="utf-8")
    with pytest.raises(tables.TableEditError, match="Invalid cloth shading"):
        tables.read_table_edit_mod(folder)
