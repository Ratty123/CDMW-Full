"""Glow, glass and surface edits on template parts with unusual materials."""

from types import SimpleNamespace

import pytest

from cdmw.core.material_shader_controls import material_variant_fragments
from cdmw.core.pac_xml_standard_material import find_material_wrappers
from cdmw.domain.new_item.spec import GlowChoice, SurfaceEdit
from cdmw.services import new_item_template_materials as materials
from cdmw.services.new_item_planning import ModelFiles, NewItemPlanError
from cdmw.services.new_item_surface import apply_surface_settings
from cdmw.services.new_item_template_model import prepare_template_model, template_material_facts
from cdmw.services.new_item_variants import xml_path

PAC = "character/model/looks_test.pac"
XML = xml_path(PAC)
BASE = "character/texture/looks_test.dds"
NORMAL = "character/texture/looks_test_n.dds"
LOST = "character/texture/not_shipped_n.dds"
GLOW = GlowChoice(("Cape",), (1.0, 0.5, 0.25), 4.0)


def wrapper(name, shader, **textures):
    rows = "".join(
        f'<MaterialParameterTexture StringItemID="{role}" ItemID="{7 - index}" _name="{role}" Index="{index}">'
        f'<ResourceReferencePath_ITexture Name="_value" _path="{path}"/></MaterialParameterTexture>'
        for index, (role, path) in enumerate(textures.items()))
    return (f'<SkinnedMeshMaterialWrapper _subMeshName="{name}">'
            f'<Material Name="_resourceMaterial" _materialName="{shader}">'
            f'<Vector Name="_parameters">{rows}</Vector></Material></SkinnedMeshMaterialWrapper>')


def sidecar(*variants):
    return "<ModelPropertyList>" + "".join(
        f"<ModelProperty>{''.join(rows)}</ModelProperty>" for rows in variants) + "</ModelPropertyList>"


def game(*variants, absent=()):
    files = {PAC: b"geometry", XML: sidecar(*variants).encode(), BASE: b"base", NORMAL: b"normal"}
    for path in absent:
        files.pop(path)
    family = SimpleNamespace(files_for=lambda kind: (SimpleNamespace(path=PAC, exists=True),) if kind == "pac" else ())
    return SimpleNamespace(payload=files.__getitem__, has_entry=files.__contains__, family=lambda key: family)


@pytest.fixture(autouse=True)
def baked(monkeypatch):
    """Record what is baked; the texture tools themselves are covered elsewhere."""

    seen = []

    def bake(row, bindings, payloads, model_path, output, index, report, stop_event):
        seen.append((row.submesh_name, row.shader, tuple(binding.texture_path for binding in bindings)))
        return {"base": b"new base", "normal": b"new normal", "material": b"new surface"}

    monkeypatch.setattr(materials, "_bake_material_maps", bake)
    monkeypatch.setattr("cdmw.core.texture_native.native_texture_backend_identity", lambda: "test")
    monkeypatch.setattr("cdmw.services.new_item_materials.encode_emissive_solid", lambda **_: b"white")
    materials._BAKE_CACHE.clear()
    yield seen
    materials._BAKE_CACHE.clear()


def rows_of(files):
    text = files.side_files[XML].decode()
    assert "#cdmw" not in text
    return [find_material_wrappers(fragment) for fragment in material_variant_fragments(text)]


@pytest.mark.parametrize("shader", ["SkinnedMeshCloth_Ver2", "SkinnedMeshAnimalHair", "SkinnedMeshSkin"])
def test_a_glow_is_prepared_for_materials_that_have_none(baked, shader):
    snapshot = game([wrapper("Cape", shader, _baseColorTexture=BASE, _normalTexture=NORMAL)])
    files = prepare_template_model(snapshot, (PAC,), glow=GLOW)
    [[row]] = rows_of(files)
    assert "Emissive" in row.shader and row.value("_emissiveColor") == "#FF8040FF"
    assert files.side_files[row.textures["_baseColorTexture"]] == b"new base"
    assert files.side_files[row.textures["_emissiveIntensityTexture"]] == b"white"
    assert [entry[1] for entry in baked] == [shader]
    assert "not retained" in " ".join(files.notes)


def test_a_texture_the_game_does_not_ship_is_left_out(baked):
    snapshot = game([wrapper("Cape", "SkinnedMeshCloth_Ver2", _baseColorTexture=BASE, _normalTexture=LOST)])
    files = prepare_template_model(snapshot, (PAC,), glow=GLOW)
    assert baked[0][2] == (BASE,)
    assert any(LOST in note for note in files.notes)
    # The Mesh Editor edits the model's own files, so it keeps asking for all of them.
    with pytest.raises(NewItemPlanError, match="missing texture"):
        materials.bake_template_translucency(
            snapshot, sidecar([wrapper("Cape", "SkinnedMeshCloth_Ver2", _normalTexture=LOST)]), PAC, {"cape": (0.1, 0.3)})


def variants_with(blank):
    coloured = wrapper("Cape", "SkinnedMeshCloth_Ver2", _baseColorTexture=BASE, _normalTexture=NORMAL)
    return [coloured], [wrapper("Cape", blank, _normalTexture=NORMAL)], [coloured]


@pytest.mark.parametrize("blank", ["SkinnedMeshStandard", "SkinnedMeshGhost"])
def test_a_blank_variant_does_not_stop_a_glow_on_the_others(baked, blank):
    files = prepare_template_model(game(*variants_with(blank)), (PAC,), glow=GLOW)
    [[first], [middle], [last]] = rows_of(files)
    assert first.textures["_baseColorTexture"] in files.side_files and last.textures["_baseColorTexture"] in files.side_files
    assert {row.submesh_name for row in (first, middle, last)} == {"Cape"}
    if blank == "SkinnedMeshGhost":
        assert middle.shader == blank and "_emissiveIntensityTexture" not in middle.textures
    else:  # an empty standard material can glow without being prepared
        assert "_emissiveIntensityTexture" in middle.textures
    assert all(entry[1] != blank for entry in baked)


def test_a_blank_variant_is_kept_out_of_glass_and_surface_edits():
    original = sidecar(*variants_with("SkinnedMeshStandard"))
    text, notes = materials.set_aside_blank_variants(original, PAC, {"cape"}, set())
    first, middle, last = (find_material_wrappers(part)[0].submesh_name for part in material_variant_fragments(text))
    assert first == last == "Cape" and middle != "Cape" and len(notes) == 1
    assert materials.restore_blank_variants(text) == original


def test_facts_name_the_parts_that_cannot_be_changed():
    coloured = {"_baseColorTexture": BASE}
    snapshot = game(
        [wrapper("Cape", "SkinnedMeshCloth_Ver2", **coloured), wrapper("Screen", "SkinnedMeshStandard"),
         wrapper("Ghost", "SkinnedMeshGhost", _normalTexture=NORMAL)],
        [wrapper("Cape", "SkinnedMeshGhost"), wrapper("Screen", "SkinnedMeshStandard")])
    facts = template_material_facts(snapshot, 1)
    assert facts.no_colour[PAC] == {"screen", "ghost"}
    assert facts.no_glow[PAC] == {"ghost"}


def test_roughness_can_be_set_on_a_material_without_a_surface_map(monkeypatch):
    monkeypatch.setattr("cdmw.services.new_item_surface._encode_surface",
                        lambda payload, values, **_: repr((payload, values)).encode())
    text = sidecar([wrapper("Cape", "SkinnedMeshStandard", _baseColorTexture=BASE)])
    files = ModelFiles(pac_data=b"", side_files={XML: text.encode(), BASE: b"base"})
    result = apply_surface_settings(files, (("Cape", SurfaceEdit(roughness=0.4, metallic=0.7)),))
    [[row]] = rows_of(result)
    assert result.side_files[row.textures["_materialTexture"]] == b"(None, (0.4, 0.7))"
    assert row.textures["_baseColorTexture"] == BASE
    # A map that is named but not there is still a fault.
    lost = text.replace(BASE + '"/></MaterialParameterTexture>',
                        BASE + '"/></MaterialParameterTexture><MaterialParameterTexture StringItemID="_materialTexture" '
                        f'ItemID="6" _name="_materialTexture" Index="1"><ResourceReferencePath_ITexture Name="_value" _path="{LOST}"/>'
                        "</MaterialParameterTexture>")
    with pytest.raises(NewItemPlanError, match="_materialTexture"):
        apply_surface_settings(ModelFiles(pac_data=b"", side_files={XML: lost.encode(), BASE: b"base"}),
                               (("Cape", SurfaceEdit(roughness=0.4)),))
