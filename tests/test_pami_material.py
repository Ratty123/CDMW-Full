"""Lossless `.pami` / `.pac_xml` edits: only the edited characters change. Owned text, no game bytes."""

import pytest

from cdmw.core.pami_material import (
    FORMAT_PAC_XML,
    FORMAT_PAMI,
    MaterialSidecarError,
    apply_material_edit,
    read_material_sidecar,
    retarget_sidecar_paths,
    set_static_mesh,
)

PAMI = """<StaticMeshInstance Version="1">\r
\t<StaticMesh Path="object/ship/cd_ship_prow.pam"/>\r
\t<MaterialData>\r
\t\t<Material PrimitiveName="hull_wood" Extra="keep">\r
\t\t\t<Common MaterialName="Standard">\r
\t\t\t\t<RepresentColor x="0.164706" y="0.137255" z="0.12549"/>\r
\t\t\t</Common>\r
\t\t\t<Unknown Thing="stays"><Deep/></Unknown>\r
\t\t\t<Parameters>\r
\t\t\t\t<MaterialParameterTexture Name="_baseColorTexture" Value="object/texture/wood.dds"/>\r
\t\t\t\t<MaterialParameterTexture Name="_normalTexture" Value="object/texture/wood_n.dds"/>\r
\t\t\t\t<MaterialParameterColor Name="_tintColor" Value="0.600000 0.600000 0.600000"/>\r
\t\t\t\t<MaterialParameterFloat Name="_alphaHeightIntensity" Value="0.104000"/>\r
\t\t\t</Parameters>\r
\t\t</Material>\r
\t\t<Material PrimitiveName="gold_trim">\r
\t\t\t<Common MaterialName="Metal"/>\r
\t\t\t<Parameters>\r
\t\t\t\t<MaterialParameterTexture Name="_baseColorTexture" Value="object/texture/gold.dds"/>\r
\t\t\t</Parameters>\r
\t\t</Material>\r
\t</MaterialData>\r
</StaticMeshInstance>\r
"""

PAC_XML = "\ufeff" + """<SkinnedMeshPropertyCommon ReflectObjectXMLDataVersion="9" _physicsFileName="character/model/s/sail.hkt"/>
<ModelPropertyList>
\t<ModelProperty Index="0">
\t\t<SkinnedMeshMaterialWrapper ItemID="1" _subMeshName="sail_cloth" _jiggleWindWeight="0">
\t\t\t<Material Name="_resourceMaterial" _materialName="SkinnedMeshSail_Ver2">
\t\t\t\t<MaterialParameterTexture StringItemID="_baseColorTexture" ItemID="7" _name="_baseColorTexture" Index="0">
\t\t\t\t\t<ResourceReferencePath_ITexture Name="_value" _path="character/texture/sail.dds"/>
\t\t\t\t</MaterialParameterTexture>
\t\t\t\t<MaterialParameterColor StringItemID="_tintColorR" ItemID="9" _name="_tintColorR" _value="#f2f2f280" Index="6"/>
\t\t\t\t<MaterialParameterFloat StringItemID="_sheen" ItemID="10" _name="_sheen" _value="0.400000" Index="51"/>
\t\t\t</Material>
\t\t</SkinnedMeshMaterialWrapper>
\t</ModelProperty>
</ModelPropertyList>
"""


def test_pami_reads_mesh_materials_and_parameters():
    sidecar = read_material_sidecar(PAMI.encode(), "a.pami")
    assert sidecar.format == FORMAT_PAMI and not sidecar.bom
    assert sidecar.static_mesh == "object/ship/cd_ship_prow.pam"
    assert [m.name for m in sidecar.materials] == ["hull_wood", "gold_trim"]
    assert sidecar.materials[0].represent_color == pytest.approx((0.164706, 0.137255, 0.12549))
    assert sidecar.texture_paths == ("object/texture/wood.dds", "object/texture/wood_n.dds", "object/texture/gold.dds")
    assert sidecar.parameter("hull_wood", "_tintColor").value == "0.600000 0.600000 0.600000"


def test_pami_edits_change_only_their_values():
    data = PAMI.encode()
    out, count = apply_material_edit(data, parameter="_baseColorTexture", value="object/texture/new.dds",
                                     material="gold_trim", path="a.pami")
    assert count == 1
    assert out == data.replace(b"object/texture/gold.dds", b"object/texture/new.dds")
    out, count = apply_material_edit(data, parameter="_baseColorTexture", value="object/texture/all.dds", path="a.pami")
    assert count == 2 and out.count(b"object/texture/all.dds") == 2
    out, _ = apply_material_edit(data, parameter="_tintColor", value="1 0.5 0", kind="color", path="a.pami")
    assert out == data.replace(b'Value="0.600000 0.600000 0.600000"', b'Value="1.000000 0.500000 0.000000"')
    out, _ = apply_material_edit(data, parameter="RepresentColor", value="1 1 1", kind="color", material="hull_wood",
                                 path="a.pami")
    assert b'<RepresentColor x="1.000000" y="1.000000" z="1.000000"/>' in out
    assert b'<Unknown Thing="stays"><Deep/></Unknown>' in out and b"\r\n" in out and b'Extra="keep"' in out
    assert apply_material_edit(data, parameter="_missing", value="object/x.dds", path="a.pami") == (data, 0)


def test_pami_mesh_and_paths_retarget_in_place():
    data = PAMI.encode()
    assert set_static_mesh(data, "object/ship/cd_ship_prow_cdmw1990000.pam") == data.replace(
        b"cd_ship_prow.pam", b"cd_ship_prow_cdmw1990000.pam")
    out, count = retarget_sidecar_paths(data, {"/Object/Texture/Wood.dds": "object/texture/wood_cdmw1.dds"})
    assert count == 1 and out == data.replace(b"texture/wood.dds", b"texture/wood_cdmw1.dds")
    assert isinstance(set_static_mesh(PAMI, "x.pam"), str)


def test_pac_xml_keeps_the_bom_and_writes_hex_colours_with_their_alpha():
    data = PAC_XML.encode("utf-8")
    sidecar = read_material_sidecar(data, "sail.pac_xml")
    assert sidecar.format == FORMAT_PAC_XML and sidecar.bom
    assert sidecar.materials[0].name == "sail_cloth" and sidecar.materials[0].shader == "SkinnedMeshSail_Ver2"
    assert sidecar.texture_paths == ("character/texture/sail.dds",)
    out, count = apply_material_edit(data, parameter="_tintColorR", value="1 0 0", kind="color", path="sail.pac_xml")
    assert count == 1 and out == data.replace(b"#f2f2f280", b"#ff000080")
    out, _ = apply_material_edit(data, parameter="_baseColorTexture", value="character/texture/sail_red.dds",
                                 path="sail.pac_xml")
    assert out.startswith(b"\xef\xbb\xbf") and out == data.replace(b"texture/sail.dds", b"texture/sail_red.dds")
    out, _ = apply_material_edit(data, parameter="_sheen", value="0.25", kind="float", path="sail.pac_xml")
    assert out == data.replace(b'_value="0.400000"', b'_value="0.250000"')
    out, count = retarget_sidecar_paths(data, {"character/model/s/sail.hkt": "character/model/s/sail_cdmw1.hkt"},
                                        "sail.pac_xml")
    assert count == 1 and out == data.replace(b"s/sail.hkt", b"s/sail_cdmw1.hkt")


def test_unreadable_or_unsafe_input_is_refused():
    with pytest.raises(MaterialSidecarError, match="not a .pami"):
        read_material_sidecar(b"<Other/>", "x.pami")
    with pytest.raises(MaterialSidecarError, match="UTF-8"):
        read_material_sidecar(b"\xff\xfe<", "x.pami")
    with pytest.raises(MaterialSidecarError, match="cannot be written"):
        apply_material_edit(PAMI, parameter="_baseColorTexture", value='a"b.dds', path="a.pami")
    with pytest.raises(MaterialSidecarError, match="RepresentColor"):
        apply_material_edit(PAC_XML, parameter="RepresentColor", value="1 1 1", kind="color", path="s.pac_xml")
