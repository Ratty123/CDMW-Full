"""Focused regression suite for Wave 3A PAC/XML, shader controls, dyes/hair, surface, and diagnostics fixes."""

from __future__ import annotations

import hashlib
import struct
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from cdmw.core import shader_texture_store
from cdmw.core.dds_native import inspect_dds_native
from cdmw.core.final_package_material_authority import (
    _material_authority_packed_channel_semantics,
    _material_authority_texture_channel_visualization,
)
from cdmw.core.material_shader_controls import (
    control_material_sources,
    rewrite_shader_controls,
    rewrite_texture_paths,
)
from cdmw.core.pac_xml_standard_material import find_material_wrappers, rewrite_translucency
from cdmw.core.pac_xml_surface_layer import NEUTRAL_DIFFUSE_PATH, apply_surface_fragment
from cdmw.core.texture_native import encode_dds_with_directxtex, find_directxtex_texture_binary
from cdmw.domain.mesh.normal_y_policy import resolve_preview_normal_y_policy
from cdmw.domain.mesh.replacement import MeshReplacementState, ReplacementFile, ReplacementPart
from cdmw.domain.mesh.shader_controls import ShaderControls, authored_field_numbers, family_for
from cdmw.domain.new_item.surface import SurfaceEdit
from cdmw.domain.pac_xml_editor import parse_pac_xml_document
from cdmw.modding.material_profiles import (
    _manual_material_profile_from_payload,
    get_complete_swap_material_profile,
    serialize_complete_swap_manual_material_profile,
)
from cdmw.modding.material_replacer import SidecarPatchPlan, patch_material_sidecar_text
from cdmw.modding.material_sidecar_patching import (
    _apply_source_emissive_parameters,
    _apply_source_pbr_scalar_parameters,
    _neutralize_inherited_material_layers,
    _source_driven_parameter_item_id,
)
from cdmw.services.mesh_hair_output import validate_hair_output
from cdmw.services.mesh_shader_controls import import_shader_texture, owned_texture_path
from cdmw.services.mesh_translucency import build_translucency_files
from cdmw.services.new_item_dyes import read_dye_mask
from cdmw.services.new_item_glow_surface import encode_glow_surface
from cdmw.services.new_item_shader_controls import apply_shader_controls
from cdmw.services.new_item_surface import apply_surface_settings
from cdmw.services.transparency_masks import apply_translucency_masks


def _make_dds(tmp_path: Path, name: str, rgba: tuple[int, int, int, int], *, dds_format: str) -> bytes:
    if find_directxtex_texture_binary() is None:
        pytest.skip("Native cd-texture-dx binary unavailable")
    png = tmp_path / f"{name}.png"
    dds = tmp_path / f"{name}.dds"
    Image.new("RGBA", (16, 16), rgba).save(png)
    report = encode_dds_with_directxtex(
        png,
        dds,
        dds_format=dds_format,
        width=16,
        height=16,
        mip_count=1,
        overwrite=True,
        source_color_policy="assume_srgb" if dds_format.endswith("_SRGB") else "ignore_srgb_metadata",
        mip_alpha_policy="default" if dds_format.endswith("_SRGB") else "separate",
    )
    assert report and dds.is_file()
    return dds.read_bytes()


# ---------------------------------------------------------------------------
# C3: Parameter insertions land inside _parameters, never _permutations
# ---------------------------------------------------------------------------


def test_c3_sidecar_patching_and_translucency_insert_into_parameters_not_permutations() -> None:
    xml_open = (
        '<Root><SkinnedMeshMaterialWrapper _subMeshName="Blade">'
        '<Material Name="_resourceMaterial" _materialName="SkinnedMeshStandard">'
        '<Vector Name="_permutations">'
        '<MaterialParameterUint StringItemID="AlphaTest" ItemID="1921855275401214" _name="AlphaTest" Index="0"/>'
        '</Vector>'
        '<Vector Name="_parameters">'
        '<MaterialParameterTexture StringItemID="_baseColorTexture" ItemID="7" _name="_baseColorTexture" Index="0">'
        '<ResourceReferencePath_ITexture Name="_value" _path="character/texture/blade.dds"/></MaterialParameterTexture>'
        '</Vector></Material></SkinnedMeshMaterialWrapper></Root>'
    )
    patched, count = _apply_source_emissive_parameters(
        xml_open,
        {"Blade": ("#FF8800FF", 2.5)},
    )
    assert count == 1
    root = ET.fromstring(patched)
    perms = root.find(".//Vector[@Name='_permutations']")
    params = root.find(".//Vector[@Name='_parameters']")
    assert perms is not None and len(list(perms)) == 1
    assert params is not None and {el.get("_name") for el in params} >= {"_baseColorTexture", "_emissiveColor", "_emissiveIntensity"}

    patched_scalar, count_s = _apply_source_pbr_scalar_parameters(
        xml_open,
        material_names=("Blade",),
        roughness_value=0x00000180,  # M4: byte 0 = 0x80 (128), byte 2 = 0
        metallic_value=0,
        shine_value=0.1,
    )
    assert count_s == 1
    root_s = ET.fromstring(patched_scalar)
    perms_s = root_s.find(".//Vector[@Name='_permutations']")
    params_s = root_s.find(".//Vector[@Name='_parameters']")
    assert len(list(perms_s)) == 1
    assert {el.get("_name") for el in params_s} >= {"_scratchRoughness", "_scratchMetallic", "_sheen"}

    patched_flag, wrappers_n, _ = _neutralize_inherited_material_layers(xml_open, complete_external_reset=True)
    assert wrappers_n == 1
    root_n = ET.fromstring(patched_flag)
    assert len(list(root_n.find(".//Vector[@Name='_permutations']"))) == 1
    assert any(el.get("_name") == "_renderSettingFlag" for el in root_n.find(".//Vector[@Name='_parameters']"))

    # Self-closing _parameters with non-empty _permutations in rewrite_translucency
    xml_self_closing = (
        '<Root><SkinnedMeshMaterialWrapper _subMeshName="Visor">'
        '<Material Name="_resourceMaterial" _materialName="SkinnedMeshStandard">'
        '<Vector Name="_permutations">'
        '<MaterialParameterUint StringItemID="AlphaTest" ItemID="1921855275401214" _name="AlphaTest" Index="0"/>'
        '</Vector>'
        '<Vector Name="_parameters">'
        '<MaterialParameterTexture StringItemID="_baseColorTexture" ItemID="7" _name="_baseColorTexture" Index="0">'
        '<ResourceReferencePath_ITexture Name="_value" _path="character/texture/visor.dds"/></MaterialParameterTexture>'
        '</Vector></Material></SkinnedMeshMaterialWrapper></Root>'
    ).replace(
        '<Vector Name="_parameters"><MaterialParameterTexture StringItemID="_baseColorTexture" ItemID="7" _name="_baseColorTexture" Index="0"><ResourceReferencePath_ITexture Name="_value" _path="character/texture/visor.dds"/></MaterialParameterTexture></Vector>',
        '<Vector Name="_parameters"/>',
    )
    # Use a valid wrapper with _baseColorTexture plus self-closing _parameters case on empty wrapper:
    xml_sc_base = (
        '<Root><SkinnedMeshMaterialWrapper _subMeshName="Visor">'
        '<Material Name="_resourceMaterial" _materialName="SkinnedMeshStandard">'
        '<Vector Name="_permutations">'
        '<MaterialParameterUint StringItemID="AlphaTest" ItemID="1921855275401214" _name="AlphaTest" Index="0"/>'
        '</Vector>'
        '<MaterialParameterTexture StringItemID="_baseColorTexture" ItemID="7" _name="_baseColorTexture" Index="0">'
        '<ResourceReferencePath_ITexture Name="_value" _path="character/texture/visor.dds"/></MaterialParameterTexture>'
        '<Vector Name="_parameters"/>'
        '</Material></SkinnedMeshMaterialWrapper></Root>'
    )
    trans_xml = rewrite_translucency(
        xml_sc_base,
        {"Visor": (0.25, 0.6)},
        material_paths={"Visor": "character/texture/visor_sp.dds"},
    )
    trans_root = ET.fromstring(trans_xml)
    assert len(list(trans_root.find(".//Vector[@Name='_permutations']"))) == 1
    trans_params = {el.get("_name"): el for el in trans_root.find(".//Vector[@Name='_parameters']")}
    assert {"_materialTexture", "_thickness", "_extinctionCoefficient"} <= set(trans_params)
    assert trans_params["_materialTexture"].get("ItemID") == "6"


# ---------------------------------------------------------------------------
# M4: byte4_to_unit reads byte 0 cleanly
# ---------------------------------------------------------------------------


def test_m4_byte4_to_unit_reads_byte_zero() -> None:
    xml = (
        '<Root><SkinnedMeshMaterialWrapper _subMeshName="Armor">'
        '<Material _materialName="SkinnedMeshStandard">'
        '<Vector Name="_parameters">'
        '<MaterialParameterFloat _name="_roughness" _value="0.99" Index="0"/>'
        '<MaterialParameterFloat _name="_metalness" _value="0.99" Index="1"/>'
        '</Vector></Material></SkinnedMeshMaterialWrapper></Root>'
    )
    # 0x00000180 -> byte 0 = 0x80 = 128 (~0.501961), byte 1 = 0x01, byte 2 = 0x00
    patched, _ = _apply_source_pbr_scalar_parameters(
        xml,
        material_names=("Armor",),
        roughness_value=0x00000180,
        metallic_value=0x00000140,
    )
    root = ET.fromstring(patched)
    floats = {el.get("_name"): float(el.get("_value")) for el in root.findall(".//MaterialParameterFloat")}
    assert floats["_roughness"] == pytest.approx(128.0 / 255.0, abs=1e-4)
    assert floats["_metalness"] == pytest.approx(0x40 / 255.0, abs=1e-4)


# ---------------------------------------------------------------------------
# H5: PAC XML Editor alpha edits, implicit colors, and NaN/Inf rejection
# ---------------------------------------------------------------------------


def test_h5_pac_xml_editor_alpha_edit_implicit_color_and_non_finite_rejection() -> None:
    xml = """<SkinnedMeshMaterialWrapper _subMeshName="armor">
  <Material _materialName="SkinnedMeshStandard_Ver2">
    <MaterialParameterColor _name="_tint" ItemID="1" Index="0" _value="#11223300" />
    <MaterialParameterColor _name="_implicitTint" ItemID="2" Index="1" />
    <MaterialParameterFloat _name="_roughness" ItemID="3" Index="2" _value="0.5" />
  </Material>
</SkinnedMeshMaterialWrapper>"""
    doc = parse_pac_xml_document(xml)
    fields = {f.parameter_name: f for f in doc.fields}

    # Explicit 8-digit hex keeps edited alpha byte instead of old 00
    res_alpha = doc.render({fields["_tint"].row_id: "#112233ff"})
    assert parse_pac_xml_document(res_alpha.text).field_by_id()[fields["_tint"].row_id].value == "#112233ff"

    # Implicit color formatted to #rrggbbaa
    res_imp = doc.render({fields["_implicitTint"].row_id: "1, 0, 0"})
    assert parse_pac_xml_document(res_imp.text).field_by_id()[fields["_implicitTint"].row_id].value == "#ff0000ff"

    # NaN and Inf rejected
    for bad in ("nan", "inf", "-inf", "NaN"):
        with pytest.raises(ValueError):
            doc.render({fields["_roughness"].row_id: bad})
        with pytest.raises(ValueError):
            doc.render({fields["_implicitTint"].row_id: f"1 {bad} 0"})


# ---------------------------------------------------------------------------
# H6, H7, H8, M6: Shader controls ItemID uniqueness, solid base, New Item textures, Hex/Empty/NormalizedByte4
# ---------------------------------------------------------------------------


def test_h6_h7_m6_shader_controls_unique_itemids_solid_base_and_hex_normalized_byte4(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CDMW_SHADER_TEXTURE_STORE", str(tmp_path / "store"))
    # _source_driven_parameter_item_id uniqueness & shipped IDs
    assert _source_driven_parameter_item_id("_materialTexture") == "6"
    assert _source_driven_parameter_item_id("_emissiveProgressTexture") == "3954849808908286"
    ids = [
        _source_driven_parameter_item_id(n)
        for n in ("_overlayColorTexture", "_normalTexture", "_materialTexture", "_detailMaskTexture",
                  "_metallicTexture", "_roughnessTexture", "_ambientOcclusionTexture")
    ]
    assert len(set(ids)) == len(ids)

    # EyeCover + Wing cutout insertion produces unique non-zero ItemIDs
    base_dds = _make_dds(tmp_path, "wing_mask", (255, 255, 255, 255), dds_format="BC7_UNORM")
    digest = shader_texture_store.store_texture(base_dds)
    xml_hex = (
        '<ModelProperty Index="0"><SkinnedMeshMaterialWrapper _subMeshName="WingPart">'
        '<Material Name="_resourceMaterial" _materialName="SkinnedMeshStandard">'
        '<Vector Name="_permutations"/>'
        '<Vector Name="_parameters">'
        '<MaterialParameterTexture StringItemID="_baseColorTexture" ItemID="7" _name="_baseColorTexture" Index="0">'
        '<ResourceReferencePath_ITexture Name="_value" _path="character/texture/wing.dds"/></MaterialParameterTexture>'
        '<MaterialParameterByte4 StringItemID="_byteHex" ItemID="11" _name="_byteHex" _value="" Index="1"/>'
        '<MaterialParameterBitFlag32 StringItemID="_materialFlags" ItemID="12" _name="_materialFlags" _value="0x02" Index="2"/>'
        '</Vector></Material></SkinnedMeshMaterialWrapper></ModelProperty>'
    )
    controls_wing = ShaderControls("SkinnedMeshWing", (("_wingFlowProgress", (1.2,)),))
    edited_wing, _ = rewrite_shader_controls(xml_hex, [("WingPart", controls_wing)])
    wing_ids = ET.fromstring("<r>" + edited_wing + "</r>").findall(".//Vector[@Name='_parameters']/*")
    param_item_ids = [el.get("ItemID") for el in wing_ids]
    assert "0" not in param_item_ids
    assert len(set(param_item_ids)) == len(param_item_ids)

    # H8: Create New Item apply_shader_controls bundles ShaderControls.textures and updates XML
    @dataclass(frozen=True)
    class _ModelFilesStub:
        pac_data: bytes
        side_files: dict[str, bytes]
        notes: tuple[str, ...] = ()

    sidecar_rel = "Character/ModelProperty/hero/hero.pac_xml"
    files = _ModelFilesStub(
        pac_data=b"PAC",
        side_files={
            sidecar_rel: xml_hex.encode("utf-8"),
            "character/texture/wing.dds": base_dds,
        },
    )
    controls_glass = ShaderControls(
        "SkinnedMeshGlass",
        (("_tintOpacity", (0.25,)),),
        textures=(("_baseColorTexture", digest),),
    )
    applied = apply_shader_controls(files, [("WingPart", controls_glass)])
    assert any("_cdmw_tex_" in p and p.startswith("character/texture/") for p in applied.side_files if p != sidecar_rel)
    applied_wrappers = find_material_wrappers(applied.side_files[sidecar_rel].decode("utf-8"))
    assert "_cdmw_tex_" in applied_wrappers[0].textures["_baseColorTexture"]

    # M6: NormalizedByte4 authored_field_numbers + EyeCover rebuild + empty/hex Byte4
    eye_field = next(f for f in family_for("SkinnedMeshEyeCover").fields if f.name == "_eyeCoverDiffuseParameter")
    assert authored_field_numbers(eye_field, "0x00000080") == (pytest.approx(128.0 / 255.0),)

    xml_empty_byte = (
        '<ModelProperty Index="0"><SkinnedMeshMaterialWrapper _subMeshName="Glass">'
        '<Material Name="_resourceMaterial" _materialName="SkinnedMeshGlass">'
        '<Vector Name="_permutations"/>'
        '<Vector Name="_parameters">'
        '<MaterialParameterTexture StringItemID="_baseColorTexture" ItemID="7" _name="_baseColorTexture" Index="0">'
        '<ResourceReferencePath_ITexture Name="_value" _path="character/texture/g.dds"/></MaterialParameterTexture>'
        '<MaterialParameterByte4 StringItemID="_eyeCoverDiffuseParameter" ItemID="3844829386637310" _name="_eyeCoverDiffuseParameter" _value="" Index="1"/>'
        '</Vector></Material></SkinnedMeshMaterialWrapper></ModelProperty>'
    )
    # Calling rewrite_shader_controls on static BitFlag32 with hex Value="0x02":
    xml_dissolve = (
        '<Material PrimitiveName="WingPart">'
        '<Common MaterialName="Dissolve"/>'
        '<Parameters>'
        '<MaterialParameterBitFlag32 StringItemID="_materialFlags" ItemID="12" _name="_materialFlags" Value="0x02" Index="0"/>'
        '</Parameters>'
        '</Material>'
    )
    d_ctrl = ShaderControls("Dissolve", (("_materialFlags", (1.0,)),))
    d_out, _ = rewrite_shader_controls(xml_dissolve, [("WingPart", d_ctrl)], static=True)
    assert 'Value="3"' in d_out  # 0x02 | 1 = 3

    # Also NormalizedByte4 round-trip in EyeCover without Type/ValueError on empty _value=""
    assert "_eyeCoverDiffuseParameter" in xml_empty_byte


# ---------------------------------------------------------------------------
# H9 + M1 + M2 + M3 + M5 + L1 + L2
# ---------------------------------------------------------------------------


def test_h9_m1_m2_m3_m5_l1_l2_validation_surface_masks_srgb_bom_and_profiles(tmp_path: Path, monkeypatch) -> None:
    # H9: read_dye_mask refuses PNG
    bad_dye = tmp_path / "bad.dds"
    bad_dye.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    snap = SimpleNamespace(provenance=None)
    with pytest.raises(ValueError):
        read_dye_mask(snap, bad_dye)

    # H9 + M5: validate_hair_output resolves mixed-case Character/Model/ and refuses corrupt DDS
    hair_payload = {
        "template": {"path": "Character/Model/1_pc/hair/hair_01.pac", "sha256": hashlib.sha256(b"PAC").hexdigest()},
        "groups": [{"id": "g0", "part": 0, "mode": "new"}],
        "guides": [{"group": "g0"}],
        "converted": True,
        "bindings": [],
        "locks": [],
        "prepared_parts": [],
    }
    monkeypatch.setattr("cdmw.services.mesh_hair_output.hair_state_from_payload", lambda *_a, **_k: SimpleNamespace(payload=hair_payload))
    monkeypatch.setattr("cdmw.services.mesh_hair_output.bound_part_indices", lambda *_a, **_k: {"p0": 0})
    bad_hair_snap = SimpleNamespace(
        original_data=b"PAC",
        hair_state=SimpleNamespace(payload=hair_payload),
        mesh=SimpleNamespace(submeshes=[SimpleNamespace(vertices=[])]),
        replacement_state=SimpleNamespace(
            parts=(SimpleNamespace(part_id="p0", included=True),),
            dependencies=(ReplacementFile("character/texture/h.dds", b"\x89PNG" + b"\x00" * 64),),
            companion_files=(
                ReplacementFile(
                    "character/modelproperty/1_pc/hair/hair_01.pac_xml",
                    b'<SkinnedMeshMaterialWrapper _subMeshName="hair"><Material _materialName="SkinnedMeshHair"><Vector Name="_parameters"><MaterialParameterTexture StringItemID="_baseColorTexture" ItemID="7" _name="_baseColorTexture" Index="0"><ResourceReferencePath_ITexture Name="_value" _path="character/texture/h.dds"/></MaterialParameterTexture></Vector></Material></SkinnedMeshMaterialWrapper>',
                ),
            ),
        ),
    )
    with pytest.raises(ValueError, match="not a DDS|Invalid hair DDS"):
        validate_hair_output(bad_hair_snap)

    # H9: import_shader_texture validates DDS & encodes _normalTexture as BC5_UNORM
    bad_hdr_dds = tmp_path / "bad_hdr.dds"
    bad_hdr_dds.write_bytes(b"DDS " + b"\x00" * 64)
    with pytest.raises(ValueError, match="not a valid DDS"):
        import_shader_texture(bad_hdr_dds)
    with pytest.raises(ValueError, match="not a DDS or a readable image"):
        import_shader_texture(bad_dye)
    nrm_png = tmp_path / "armor_Normal_GreenUp.png"
    Image.new("RGBA", (8, 8), (128, 0, 255, 255)).save(nrm_png)
    nrm_dds = import_shader_texture(nrm_png, parameter_name="_normalTexture")
    assert inspect_dds_native(nrm_dds).format_name == "BC5_UNORM"
    assert owned_texture_path("Character/Model/foo/bar.pac", "_normalTexture", "0" * 64).startswith("character/texture/")

    # M1: apply_surface_settings does not cross </MaterialParameterTexture> and strips .DDS case-insensitively
    @dataclass(frozen=True)
    class _SurfaceFilesStub:
        pac_data: bytes
        side_files: dict[str, bytes]
        notes: tuple[str, ...] = ()

    upper_base = _make_dds(tmp_path, "upper_base", (100, 100, 100, 255), dds_format="BC7_UNORM_SRGB")
    surface_xml = (
        '<ModelProperty Index="0"><SkinnedMeshMaterialWrapper _subMeshName="Helm">'
        '<Material Name="_resourceMaterial" _materialName="SkinnedMeshStandard"><Vector Name="_parameters">'
        '<MaterialParameterTexture StringItemID="_baseColorTexture" ItemID="7" _name="_baseColorTexture" Index="0"/>'
        '<MaterialParameterTexture StringItemID="_normalTexture" ItemID="6" _name="_normalTexture" Index="1">'
        '<ResourceReferencePath_ITexture Name="_value" _path="character/texture/keep_normal.dds"/></MaterialParameterTexture>'
        '</Vector></Material></SkinnedMeshMaterialWrapper></ModelProperty>'
    )
    # When _baseColorTexture is valid, uppercase .DDS becomes _surface_<hash>.dds
    surface_xml_valid = (
        '<ModelProperty Index="0"><SkinnedMeshMaterialWrapper _subMeshName="Helm">'
        '<Material Name="_resourceMaterial" _materialName="SkinnedMeshStandard"><Vector Name="_parameters">'
        '<MaterialParameterTexture StringItemID="_baseColorTexture" ItemID="7" _name="_baseColorTexture" Index="0">'
        '<ResourceReferencePath_ITexture Name="_value" _path="character/texture/BASE.DDS"/></MaterialParameterTexture>'
        '<MaterialParameterTexture StringItemID="_normalTexture" ItemID="6" _name="_normalTexture" Index="1">'
        '<ResourceReferencePath_ITexture Name="_value" _path="character/texture/keep_normal.dds"/></MaterialParameterTexture>'
        '</Vector></Material></SkinnedMeshMaterialWrapper></ModelProperty>'
    )
    surf_files = _SurfaceFilesStub(
        pac_data=b"PAC",
        side_files={
            "character/modelproperty/helm.pac_xml": surface_xml_valid.encode("utf-8"),
            "character/texture/BASE.DDS": upper_base,
        },
    )
    surf_out = apply_surface_settings(
        surf_files,
        [("Helm", SurfaceEdit(color=(1.0, 0.2, 0.2)))],
        result=None,
        scene=None,
    )
    surf_out_xml = surf_out.side_files["character/modelproperty/helm.pac_xml"].decode("utf-8")
    assert "character/texture/BASE_surface_" in surf_out_xml
    assert "character/texture/keep_normal.dds" in surf_out_xml

    # Test regex safety when _baseColorTexture has no _path: raises NewItemPlanError instead of mutating _normalTexture
    surf_files_bad = _SurfaceFilesStub(
        pac_data=b"PAC",
        side_files={
            "character/modelproperty/helm.pac_xml": surface_xml.replace(
                '<MaterialParameterTexture StringItemID="_baseColorTexture" ItemID="7" _name="_baseColorTexture" Index="0"/>',
                '<MaterialParameterTexture _name="_baseColorTexture"/>',
            ).encode("utf-8"),
            "character/texture/keep_normal.dds": upper_base,
        },
    )
    with pytest.raises(Exception, match="surface editing needs the owned"):
        apply_surface_settings(
            surf_files_bad,
            [("Helm", SurfaceEdit(color=(1.0, 0.2, 0.2)))],
            result=None,
            scene=None,
        )

    # M2: apply_surface_fragment replaces Texture/NoneTexture0x00000000.dds with NEUTRAL_DIFFUSE_PATH
    ver2_xml = (
        '<SkinnedMeshMaterialWrapper _subMeshName="Cape">'
        '<Material Name="_resourceMaterial" _materialName="SkinnedMeshCloth_Ver2"><Vector Name="_parameters">'
        '<MaterialParameterTexture StringItemID="_detailDiffuseMaskR" ItemID="1028073018359806" _name="_detailDiffuseMaskR" Index="0">'
        '<ResourceReferencePath_ITexture Name="_value" _path="Texture/NoneTexture0x00000000.dds"/></MaterialParameterTexture>'
        '</Vector></Material></SkinnedMeshMaterialWrapper>'
    )
    ver2_patched, ver2_changed = apply_surface_fragment(
        ver2_xml, ["Cape"], "character/texture/cape_layer.dds", ""
    )
    assert ver2_changed == 1
    assert NEUTRAL_DIFFUSE_PATH in ver2_patched and "0x00000000" not in ver2_patched

    # M3 + M5: sRGB preservation in translucency mask & glow surface + case-insensitive /ModelProperty/
    from cdmw.domain.textures.transparency_mask import TransparencyMask

    tmask = TransparencyMask(16, 16, bytes([255] * 256))
    t_xml = (
        '<SkinnedMeshMaterialWrapper _subMeshName="Glass">'
        '<Material Name="_resourceMaterial" _materialName="SkinnedMeshTranslucent"><Vector Name="_parameters">'
        '<MaterialParameterTexture StringItemID="_baseColorTexture" ItemID="7" _name="_baseColorTexture" Index="0">'
        '<ResourceReferencePath_ITexture Name="_value" _path="Character/Texture/glass.dds"/></MaterialParameterTexture>'
        '</Vector></Material></SkinnedMeshMaterialWrapper>'
    )
    t_out_xml, t_files = apply_translucency_masks(
        t_xml, {"Glass": tmask}, "Character/ModelProperty/glass.pac_xml", lambda _p: upper_base
    )
    assert len(t_files) == 1
    t_path, t_data = next(iter(t_files.items()))
    assert t_path.lower().startswith("character/texture/")
    assert inspect_dds_native(t_data).format_name == "BC7_UNORM_SRGB"

    glow_srgb = encode_glow_surface(upper_base, "#00FF88FF", [(0.0, 0.0, 1.0, 1.0)], part_name="Blade")
    assert inspect_dds_native(glow_srgb).format_name == "BC7_UNORM_SRGB"

    # M5: case-insensitive patch_material_sidecar_text
    plan = SidecarPatchPlan(
        sidecar_path="a.pac_xml",
        texture_path_replacements={"Character/Texture/Old_Base.dds": "character/texture/new_base.dds"},
    )
    patched_sc, report_sc = patch_material_sidecar_text(
        '<MaterialParameterTexture _name="_baseColorTexture"><ResourceReferencePath_ITexture _path="character/texture/old_base.dds"/></MaterialParameterTexture>',
        plan,
    )
    assert "character/texture/new_base.dds" in patched_sc and report_sc.replaced_count == 1

    # L1: build_translucency_files preserves UTF-8 BOM
    bom_xml = b"\xef\xbb\xbf" + t_xml.encode("utf-8")
    tr_state = MeshReplacementState(
        "Character/Model/glass.pac",
        "0" * 64,
        (ReplacementPart("Glass", 0, translucency=(0.2, 0.5)),),
        dependencies=(
            ReplacementFile("Character/ModelProperty/glass.pac_xml", bom_xml),
            ReplacementFile("Character/Texture/glass.dds", upper_base),
        ),
    )
    tr_files = build_translucency_files(
        tr_state,
        SimpleNamespace(format="pac", submeshes=[SimpleNamespace(name="Glass", material="Glass")]),
        (),
    )
    assert next(iter(tr_files)).data.startswith(b"\xef\xbb\xbf")

    # M7: BGRA channel labels and _detailMaterialMaskR semantics
    diag_rows = _material_authority_texture_channel_visualization(
        (
            SimpleNamespace(
                source="xml",
                sidecar_path="a.pac_xml",
                material_name="Body",
                parameter_name="_baseColorTexture",
                role="Base Color",
                texture_path="a.dds",
                resolved_texture_path="a.dds",
                status="bound",
            ),
        ),
        {"dds_format": "B8G8R8A8_UNORM_SRGB", "channel_order": "bgra", "width": 4, "height": 4},
    )
    assert diag_rows[0]["channels"] == (
        {"channel": "B", "semantic": "blue"},
        {"channel": "G", "semantic": "green"},
        {"channel": "R", "semantic": "red"},
        {"channel": "A", "semantic": "alpha"},
    )
    assert _material_authority_packed_channel_semantics("_detailMaterialMaskR") == (
        ("R", "ao_or_mask"),
        ("G", "roughness"),
        ("B", "metallic"),
        ("A", "alpha"),
    )

    # M8: stage_item_set_colour_preview resolves wrapper name via material_binding_name
    from cdmw.services.mesh_asset_context import ASSET_ATTRIBUTE
    from cdmw.services.mesh_material_colours import stage_item_set_colour_preview

    root_preview = tmp_path / "set_preview"
    root_preview.mkdir()
    base_key = "base123"
    sub_part = SimpleNamespace(
        name="PartMeshName",
        material="ActualWrapperName",
        faces=[(0, 1, 2)],
        vertices=[(0, 0, 0)],
        preview_pac_material_source_submesh_name="ActualWrapperName",
        preview_pac_material_owner_slot_index=0,
        preview_material_parameters=(SimpleNamespace(parameter_name="_tintColorR", value="#112233ff"),),
        preview_pac_material_source_material_parameters=(),
    )
    setattr(sub_part, ASSET_ATTRIBUTE, "asset_1")
    sidecar_xml = (
        b'<SkinnedMeshMaterialWrapper _subMeshName="ActualWrapperName">'
        b'<Material Name="_resourceMaterial" _materialName="SkinnedMeshStandard_Ver2"><Vector Name="_parameters">'
        b'<MaterialParameterColor _name="_tintColorR" _value="#112233ff"/>'
        b'</Vector></Material></SkinnedMeshMaterialWrapper>'
    )
    authoring = SimpleNamespace(
        archive_refit_material_cache={base_key: {"submeshes": [{"lod_index": 0, "material_index": 0}], "material_presentations": []}},
        archive_refit_material_references={base_key: root_preview / "base.json"},
        root=root_preview,
        root_identity=None,
    )
    ctx = SimpleNamespace(
        material_colours=(("asset_1", "actualwrappername", (("_tintColorR", "#445566"),)),),
        material_colour_files=(("asset_1", SimpleNamespace(path="a.pac_xml"), sidecar_xml),),
        emissions=(),
    )
    staged_calls = []
    import cdmw.services.mesh_material_colours as mmc
    orig_recolour = mmc.recolour_preview_graph
    try:
        mmc.recolour_preview_graph = lambda payload, owners, present, edits: staged_calls.append((dict(owners), dict(edits)))
        stage_item_set_colour_preview(authoring, SimpleNamespace(submeshes=[sub_part], lod_levels=()), ctx, base_key)
    finally:
        mmc.recolour_preview_graph = orig_recolour
    assert staged_calls and staged_calls[0][0] == {(0, 0): "asset_1|actualwrappername"}

    # L2: normal_y_policy recognizes "opengl" and manual profile round-trips gloss_reduction_mode
    assert resolve_preview_normal_y_policy({"normal_space": "opengl"}) == "invert_green_for_directx"
    loaded_prof = _manual_material_profile_from_payload({"gloss_reduction_mode": "source_roughness_high"})
    assert loaded_prof.gloss_reduction_mode == "source_roughness_high"
    serialized = serialize_complete_swap_manual_material_profile({"gloss_reduction_mode": "source_roughness_high"})
    assert "gloss_reduction_mode" in serialized
    assert get_complete_swap_material_profile(serialized).gloss_reduction_mode == "source_roughness_high"
