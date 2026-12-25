"""Inherited template dyes against shipped and edited variant materials."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdmw.core.item_dye_material import material_dye_bindings
from cdmw.services.new_item_dyes import prepare_dye_assignments

FIXTURE = (Path(__file__).parent / "fixtures" / "new_item_golden" / "character" / "modelproperty" / "1_pc"
           / "1_phm" / "weapon" / "1_onehandweapon" / "cd_phm_01_sword_0109.pac_xml")


def _material():
    return FIXTURE.read_bytes()


def _row(*names):
    return SimpleNamespace(submeshes=tuple(SimpleNamespace(name=name, slots=(0, 1, 2)) for name in names))


def _wired_part(material):
    return next(name for _index, name in material_dye_bindings(material))


def test_template_copy_inherits_a_shipped_row_its_material_does_not_wire():
    material = _material()
    # Shipped rows can name a part whose shipped material has no dye wiring;
    # an unedited copy keeps that row exactly as the game ships it.
    row = _row(_wired_part(material), "part_without_wiring")
    parts, result = prepare_dye_assignments(row, material, material, None, imported=False, model="sword.pac")
    assert parts == row.submeshes
    assert result == material


def test_template_copy_names_the_model_and_part_when_an_edit_removed_wiring():
    source = _material()
    part = _wired_part(source)
    edited = source.replace(b"_dyeing", b"_edited")
    with pytest.raises(ValueError, match=rf"sword\.pac: the edited material for {part} "):
        prepare_dye_assignments(_row(part), edited, source, None, imported=False, model="sword.pac")


def test_imported_material_without_wiring_still_omits_inherited_dyes():
    source = _material()
    edited = source.replace(b"_dyeing", b"_edited")
    parts, result = prepare_dye_assignments(_row(_wired_part(source)), edited, source, None, imported=True)
    assert parts == ()
    assert result == edited


def test_cleared_dyes_skip_the_wiring_check():
    source = _material()
    edited = source.replace(b"_dyeing", b"_edited")
    assert prepare_dye_assignments(_row(_wired_part(source)), edited, source, (), imported=False) == ((), edited)


def test_prefab_dye_row_for_model_updates_string_key():
    from cdmw.core.archive_format import hashlittle
    from cdmw.core.partprefab_dye_table import DyeMaterialBinding, DyeSubmesh, PrefabDyeRow

    template = PrefabDyeRow(
        key=1,
        string_key="template_armor",
        blocked=False,
        submeshes=(DyeSubmesh("body", (0, -1, -1), DyeMaterialBinding(("a", "b", "c"), bytes(12))),),
        model_path="character/model/template_armor.pac",
        generation="indexed",
        static_info_index=0,
    )
    cloned = template.for_model("character/model/custom_armor.pac")
    assert cloned.string_key == "custom_armor"
    assert cloned.key == hashlittle(b"character/model/custom_armor.pac", 0xC5EDE)


def _two_looks(second_dyed=False, first_dyed=True):
    """The fixture's material twice, as a shield has its whole and its broken look."""

    text = _material().decode("utf-8-sig")
    start, end = text.index("<ModelProperty "), text.index("</ModelProperty>") + len("</ModelProperty>")
    look = text[start:end]
    plain = look.replace("_dyeing", "_plain")
    second = (look if second_dyed else plain).replace('Index="0"', 'Index="1"', 1)
    return (text[:start] + (look if first_dyed else plain) + second + text[end:]).encode("utf-8")


def _assign(part):
    from cdmw.domain.new_item.authoring import DyeAssignment
    return (DyeAssignment(part, part, (3, 4, 5)),)


def _dye_row(part):
    from cdmw.core.partprefab_dye_table import DyeMaterialBinding, DyeSubmesh
    return SimpleNamespace(submeshes=(DyeSubmesh(part, (0, 1, 2), DyeMaterialBinding(0, ())),))


def test_a_look_the_game_ships_without_dye_wiring_stays_as_it_is():
    material = _two_looks()
    part = _wired_part(material)
    parts, result = prepare_dye_assignments(_dye_row(part), material, material, _assign(part), imported=False)
    assert parts[0].slots == (3, 4, 5)
    assert result == material


def test_a_part_without_dye_material_keeps_its_own_mapping_and_cannot_lend_it():
    from cdmw.core.item_dye_material import undyed_parts
    material = _two_looks(first_dyed=False)
    names = sorted({name for _index, name in material_dye_bindings(material)})
    assert undyed_parts(material) == set(names)
    _parts, result = prepare_dye_assignments(_dye_row(names[0]), material, material, _assign(names[0]), imported=False)
    assert result == material
    with pytest.raises(ValueError, match="has no dye material in this template"):
        prepare_dye_assignments(_dye_row(names[0]), material, material, _assign(names[0]), imported=False,
                                mask_paths={names[0]: "character/texture/mask.dds"})
