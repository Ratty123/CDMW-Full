"""Focused regression suite for Wave 3B material authority, routing, PBR, normal Y-flip, and multi-variant fixes."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import xml.etree.ElementTree as ET

import pytest
from PIL import Image

from cdmw.core import shader_texture_store
from cdmw.core.dds_native import inspect_dds_native
from cdmw.core.item_dye_material import copy_dye_materials
from cdmw.core.pac_xml_standard_material import find_material_wrappers
from cdmw.core.pac_xml_surface_layer import NEUTRAL_DIFFUSE_PATH
from cdmw.core.texture_native import (
    encode_dds_with_directxtex,
    find_directxtex_texture_binary,
    open_image_with_dds_fallback,
)
from cdmw.domain.mesh.emission import EmissionChoice
from cdmw.domain.mesh.replacement import MeshReplacementState, ReplacementFile, ReplacementPart
from cdmw.domain.textures.output import max_mips_for_size
from cdmw.modding.material_profiles import (
    CDMaterialRuntimeProfile,
    apply_global_gloss_reduction_to_profile,
    get_complete_swap_material_profile,
)
from cdmw.modding.material_rebuilt_payloads import _bake_complete_swap_material_atlas_png
from cdmw.modding.material_replacer import (
    ReplacementTextureSet,
    ReplacementTextureSlot,
    TextureReplacementReport,
)
from cdmw.modding.material_sidecar_patching import _neutralize_inherited_material_layers
from cdmw.modding.material_source_driven import (
    _complete_swap_runtime_material_mask_png_path,
    _load_grayscale_channel,
    _source_driven_slots,
)
from cdmw.modding.material_texture_payloads import _build_texture_payload
from cdmw.modding.material_texture_routing import (
    _normalize_source_texture_slot_kind,
    group_replacement_texture_sets,
)
from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
from cdmw.models import PreviewMaterialParameterInput, PreviewMaterialTextureInput
from cdmw.services.mesh_emission import build_emission_files
from cdmw.services.mesh_replacement_materials import (
    _fragment_surface_means,
    _map_mean,
    _source_surface_inputs,
)
from cdmw.services.new_item_materials import (
    SourceMaterialTextures,
    route_plain_pbr,
)
from cdmw.services.new_item_template_materials import bake_template_skin_glow
from cdmw.services.new_item_texture_overrides import apply_texture_overrides


def _make_dds(tmp_path: Path, stem: str, rgba: tuple[int, int, int, int], *, dds_format: str = "BC7_UNORM", size: tuple[int, int] = (8, 8)) -> bytes:
    if find_directxtex_texture_binary() is None:
        pytest.skip("cd-texture-dx helper unavailable")
    png = tmp_path / f"{stem}.png"
    dds = tmp_path / f"{stem}.dds"
    Image.new("RGBA", size, rgba).save(png)
    policy = "assume_srgb" if dds_format.endswith("_SRGB") else "ignore_srgb_metadata"
    assert encode_dds_with_directxtex(
        png,
        dds,
        dds_format=dds_format,
        width=size[0],
        height=size[1],
        mip_count=max_mips_for_size(*size),
        source_color_policy=policy,
    )
    return dds.read_bytes()


# ---------------------------------------------------------------------------
# C1: Ver2 neutralization binds NEUTRAL_DIFFUSE_PATH on _detailDiffuseMaskR
# ---------------------------------------------------------------------------


def test_c1_ver2_complete_external_reset_binds_neutral_detail_diffuse() -> None:
    xml = (
        '<Root><SkinnedMeshMaterialWrapper _subMeshName="Blade">'
        '<Material Name="_resourceMaterial" _materialName="SkinnedMeshStandard">'
        '<Vector Name="_permutations"/>'
        '<Vector Name="_parameters">'
        '<MaterialParameterTexture StringItemID="_overlayColorTexture" ItemID="1" _name="_overlayColorTexture" Index="0">'
        '<ResourceReferencePath_ITexture Name="_value" _path="character/texture/new_blade.dds"/></MaterialParameterTexture>'
        '<MaterialParameterTexture StringItemID="_detailDiffuseMaskR" ItemID="1028073018359806" _name="_detailDiffuseMaskR" Index="1">'
        '<ResourceReferencePath_ITexture Name="_value" _path="character/texture/old_detail.dds"/></MaterialParameterTexture>'
        '</Vector></Material></SkinnedMeshMaterialWrapper></Root>'
    )
    patched, wrappers_edited, _ = _neutralize_inherited_material_layers(
        xml,
        material_names=("Blade",),
        complete_external_reset=True,
    )
    assert wrappers_edited >= 1
    root = ET.fromstring(patched)
    tex = root.find(".//MaterialParameterTexture[@_name='_detailDiffuseMaskR']/ResourceReferencePath_ITexture")
    assert tex is not None
    assert tex.get("_path") == NEUTRAL_DIFFUSE_PATH


# ---------------------------------------------------------------------------
# C2: Per-part color adjustments survive Automatic/Manual/RuntimeXML & compose
# ---------------------------------------------------------------------------


def test_c2_per_part_color_adjustments_preserved_and_composed(tmp_path: Path) -> None:
    base_png = tmp_path / "armor_baseColor.png"
    Image.new("RGBA", (8, 8), (180, 120, 60, 255)).save(base_png)

    for profile_name in ("material_authority_detail_mask", "material_authority_manual", "material_authority_runtime_xml"):
        slot = ReplacementTextureSlot(
            material_name="Armor",
            slot_kind="base",
            source_path=base_png,
            base_color_scale=1.35,
            base_color_lift=14,
            base_color_gamma=0.82,
            base_color_saturation=1.25,
            base_color_value_max=240,
            base_color_tone_contrast=18.0,
        )
        tset = ReplacementTextureSet(material_name="Armor", slots={"base": slot})
        profile = get_complete_swap_material_profile(profile_name)
        out_slots = _source_driven_slots(tset, material_profile=profile)
        out_base = next(s for s in out_slots if s.slot_kind == "base")
        assert out_base.base_color_scale == pytest.approx(1.35)
        assert out_base.base_color_gamma == pytest.approx(0.82)
        assert out_base.base_color_saturation == pytest.approx(1.25)
        assert out_base.base_color_tone_contrast == pytest.approx(18.0)

    # Non-neutral profile (e.g. material_authority_clean_source: scale=0.90, value_max=218) composes
    slot_c = ReplacementTextureSlot(
        material_name="Armor",
        slot_kind="base",
        source_path=base_png,
        base_color_scale=1.2,
        base_color_gamma=0.8,
        base_color_saturation=1.1,
        base_color_value_max=230,
        base_color_tone_contrast=10.0,
    )
    clean_prof = get_complete_swap_material_profile("material_authority_clean_source")
    comp_base = next(
        s for s in _source_driven_slots(ReplacementTextureSet("Armor", {"base": slot_c}), material_profile=clean_prof)
        if s.slot_kind == "base"
    )
    assert comp_base.base_color_scale == pytest.approx(1.2 * 0.90)
    assert comp_base.base_color_gamma == pytest.approx(0.8 * 0.62)
    assert comp_base.base_color_saturation == pytest.approx(1.1 * 0.66)
    assert comp_base.base_color_value_max == 218


# ---------------------------------------------------------------------------
# C4: glTF normal maps tagged green_up and atlas bake flips green channel
# ---------------------------------------------------------------------------


def test_c4_gltf_normal_green_up_preserved_and_atlas_baked_inverted(tmp_path: Path) -> None:
    nrm_gltf = tmp_path / "custom_normal.png"
    nrm_greenup = tmp_path / "explicit_Normal_GreenUp.png"
    nrm_dx = tmp_path / "dx_Normal_DX.png"
    Image.new("RGBA", (8, 8), (128, 30, 255, 255)).save(nrm_gltf)
    Image.new("RGBA", (8, 8), (128, 40, 255, 255)).save(nrm_greenup)
    Image.new("RGBA", (8, 8), (128, 50, 255, 255)).save(nrm_dx)

    sm_gltf = SubMesh(name="Body", material="Body", vertices=[(0, 0, 0)], faces=[(0, 0, 0)])
    sm_gltf.preview_material_texture_inputs = (
        PreviewMaterialTextureInput(slot_kind="normal", source_texture_path=str(nrm_gltf), preview_texture_path=str(nrm_gltf), material_name="Body", confidence="gltf"),
    )
    sm_gu = SubMesh(name="Trim", material="Trim", vertices=[(0, 0, 0)], faces=[(0, 0, 0)])
    sm_gu.preview_material_texture_inputs = (
        PreviewMaterialTextureInput(slot_kind="normal", source_texture_path=str(nrm_greenup), preview_texture_path=str(nrm_greenup), material_name="Trim", confidence="gltf"),
    )
    sm_dx = SubMesh(name="Buckle", material="Buckle", vertices=[(0, 0, 0)], faces=[(0, 0, 0)])
    sm_dx.preview_material_texture_inputs = (
        PreviewMaterialTextureInput(slot_kind="normal", source_texture_path=str(nrm_dx), preview_texture_path=str(nrm_dx), material_name="Buckle", confidence="gltf"),
    )

    grouped = group_replacement_texture_sets(
        (nrm_gltf, nrm_greenup, nrm_dx),
        obj_mesh=ParsedMesh(submeshes=[sm_gltf, sm_gu, sm_dx]),
    )
    assert grouped["body"].slots["normal"].normal_space == "green_up"
    assert grouped["trim"].slots["normal"].normal_space == "green_up"
    assert grouped["buckle"].slots["normal"].normal_space == "directx"

    # Atlas bake flips green-up tile to DirectX green-down
    report = TextureReplacementReport()
    atlas_path = _bake_complete_swap_material_atlas_png(
        target_name="BodyTrim",
        rects=(
            SimpleNamespace(source_material_name="Body", x=0.0, y=0.0, width=0.5, height=1.0),
            SimpleNamespace(source_material_name="Buckle", x=0.5, y=0.0, width=0.5, height=1.0),
        ),
        texture_sets={"body": grouped["body"], "buckle": grouped["buckle"]},
        slot_kind="normal",
        padding=0,
        report=report,
        material_profile=get_complete_swap_material_profile("material_authority_detail_mask"),
    )
    assert atlas_path is not None and not report.errors
    with Image.open(atlas_path) as im:
        # Left tile ("Body") was green_up G=30 -> inverted >195 after normal normalization; Right ("Buckle") DX stayed <80
        left_px = im.getpixel((2, im.height // 2))
        right_px = im.getpixel((im.width - 3, im.height // 2))
        assert left_px[1] >= 195
        assert right_px[1] <= 80


# ---------------------------------------------------------------------------
# C5 + L2: Roughness/gloss polarity, glossiness suffix routing, metalness norm
# ---------------------------------------------------------------------------


def test_c5_l2_gloss_polarity_and_suffix_routing(tmp_path: Path) -> None:
    prof = CDMaterialRuntimeProfile(name="test_def", label="Test")
    assert prof.gloss_reduction_mode == "source_roughness_high"
    matte = apply_global_gloss_reduction_to_profile(
        get_complete_swap_material_profile("material_authority_clean_source"),
        80,
    )
    assert matte.roughness_default > 192  # Matte pushes roughness UP

    gloss_png = tmp_path / "Sword_smoothness.png"
    Image.new("RGBA", (4, 4), (200, 200, 200, 255)).save(gloss_png)
    grouped = group_replacement_texture_sets((gloss_png,))
    assert "glossiness" in grouped["sword"].slots
    tset = grouped["sword"]
    # Gloss 200 -> Roughness 55 under non-clamped true_source_clean_source profile
    clean_no_clamp = CDMaterialRuntimeProfile(
        name="clean_noclamp",
        label="Clean",
        roughness_default=128,
        gloss_reduction_mode="source_roughness_high",
    )
    mask_png = _complete_swap_runtime_material_mask_png_path(tset, clean_no_clamp)
    with Image.open(mask_png) as im:
        assert im.getpixel((0, 0))[1] == 55

    assert _normalize_source_texture_slot_kind("metalness") == "metallic"


# ---------------------------------------------------------------------------
# H1 + H10: glTF scalar factors, spec-gloss, & DirectXTex DDS fallback
# ---------------------------------------------------------------------------


def test_h1_h10_gltf_factors_spec_gloss_and_dx10_dds_fallback(tmp_path: Path) -> None:
    # H1: glTF _roughnessFactor and _metallicFactor scaling packed metallicRoughness map + factor-only + spec-gloss
    mr_png = tmp_path / "mat_metallicRoughness.png"
    Image.new("RGBA", (4, 4), (255, 200, 200, 255)).save(mr_png)
    sg_png = tmp_path / "sg_specularGlossiness.png"
    Image.new("RGBA", (4, 4), (100, 100, 100, 204)).save(sg_png)  # gloss=0.8 -> rough~0.2

    sm1 = SubMesh(name="Blade", material="Blade", vertices=[(0, 0, 0)], faces=[(0, 0, 0)])
    sm1.preview_material_parameters = (
        PreviewMaterialParameterInput(parameter_name="_roughnessFactor", value="0.5"),
        PreviewMaterialParameterInput(parameter_name="_metallicFactor", value="0.25"),
    )
    sm2 = SubMesh(name="Hilt", material="Hilt", vertices=[(0, 0, 0)], faces=[(0, 0, 0)])
    sm2.preview_material_parameters = (
        PreviewMaterialParameterInput(parameter_name="_roughnessFactor", value="0.9"),
        PreviewMaterialParameterInput(parameter_name="_metallicFactor", value="0.0"),
    )
    sm3 = SubMesh(name="Gem", material="Gem", vertices=[(0, 0, 0)], faces=[(0, 0, 0)])
    sm3.preview_material_texture_inputs = (
        PreviewMaterialTextureInput(
            slot_kind="material",
            source_texture_path=str(sg_png),
            preview_texture_path=str(sg_png),
            semantic_subtype="specular_glossiness",
            material_name="Gem",
        ),
    )
    pending = SimpleNamespace(
        source_path=str(tmp_path / "model.glb"),
        source=SimpleNamespace(
            mesh=SimpleNamespace(submeshes=[sm1, sm2, sm3]),
            material_bindings=(
                SimpleNamespace(material_name="Blade", texture_slots=(("material", str(mr_png)),)),
                SimpleNamespace(material_name="Hilt", texture_slots=()),
                SimpleNamespace(material_name="Gem", texture_slots=()),
            ),
        ),
    )
    inputs = _source_surface_inputs(pending)
    assert _map_mean(inputs["blade"]["roughness"]) == pytest.approx((200 / 255) * 0.5, abs=0.02)
    assert _map_mean(inputs["blade"]["metallic"]) == pytest.approx((200 / 255) * 0.25, abs=0.02)
    assert inputs["hilt"]["roughness"] == ("value", 0.9)
    assert inputs["hilt"]["metallic"] == ("value", 0.0)
    assert _map_mean(inputs["gem"]["roughness"]) == pytest.approx(1.0 - 204 / 255, abs=0.02)

    # H10: DX10 BC1_UNORM_SRGB / R8_UNORM decoded via DirectXTex fallback where Pillow raises NotImplementedError
    srgb_dds = _make_dds(tmp_path, "sp_srgb", (255, 102, 51, 255), dds_format="BC1_UNORM_SRGB")
    with open_image_with_dds_fallback(srgb_dds, slot_kind="material") as im:
        px = im.convert("RGB").getpixel((0, 0))
        assert px[0] > 240 and 85 <= px[1] <= 120 and 35 <= px[2] <= 70

    # H10 inside _fragment_surface_means & _load_grayscale_channel & _build_texture_payload green-up .dds
    srgb_path = tmp_path / "sp_srgb.dds"
    srgb_path.write_bytes(srgb_dds)
    loaded_g = _load_grayscale_channel(srgb_path, (4, 4), channel_index=1, default_value=0)
    assert 85 <= loaded_g.getpixel((0, 0)) <= 120

    frag = (
        '<SkinnedMeshMaterialWrapper _subMeshName="Eye"><Material Name="_resourceMaterial" _materialName="SkinnedMeshEye">'
        '<Vector Name="_parameters"><MaterialParameterTexture StringItemID="_materialTexture" ItemID="6" _name="_materialTexture" Index="0">'
        '<ResourceReferencePath_ITexture Name="_value" _path="character/texture/eye_sp.dds"/></MaterialParameterTexture></Vector></Material>'
        '</SkinnedMeshMaterialWrapper>'
    )
    means = _fragment_surface_means(
        SimpleNamespace(state=SimpleNamespace(dependencies=(ReplacementFile("character/texture/eye_sp.dds", srgb_dds),))),
        frag,
        {"eye"},
    )
    assert "eye" in means and 0.30 <= means["eye"]["_materialTexture"]["roughness"] <= 0.50

    nrm_dds = _make_dds(tmp_path, "nrm_gu", (128, 30, 255, 255), dds_format="BC5_UNORM")
    nrm_dds_path = tmp_path / "nrm_gu.dds"
    nrm_dds_path.write_bytes(nrm_dds)
    report = TextureReplacementReport()
    out_nrm = _build_texture_payload(
        ReplacementTextureSlot("Blade", "normal", nrm_dds_path, normal_space="green_up"),
        target_entry=SimpleNamespace(path="character/texture/old_n.dds"),
        read_original_texture_bytes=lambda _e: nrm_dds,
        original_texture_source_path=lambda _e: nrm_dds_path,
        report=report,
        on_log=None,
    )
    assert inspect_dds_native(out_nrm).format_name == "BC5_UNORM"
    with open_image_with_dds_fallback(out_nrm, slot_kind="normal") as im:
        assert abs(im.convert("RGB").getpixel((0, 0))[1] - 225) <= 6


# ---------------------------------------------------------------------------
# H2 + H3 + L2: New item safe XML renames, overrides, and sibling DDS template
# ---------------------------------------------------------------------------


def test_h2_h3_l2_new_item_renames_and_texture_overrides(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CDMW_SHADER_TEXTURE_STORE", str(tmp_path / "store"))
    from cdmw.services.new_item_planning import _Planner

    dds_a = _make_dds(tmp_path, "blade", (10, 20, 30, 255))
    dds_b = _make_dds(tmp_path, "gold_blade", (40, 50, 60, 255))
    override_dds = _make_dds(tmp_path, "override", (200, 10, 10, 255))
    digest = shader_texture_store.store_texture(override_dds)

    # Multi-variant XML: variant 0 declares _normalTexture ItemID="10", variant 1 only has _baseColorTexture
    sidecar_xml = (
        '\ufeff<ModelProperty Index="0"><SkinnedMeshMaterialWrapper _subMeshName="Blade">'
        '<Material Name="_resourceMaterial" _materialName="SkinnedMeshStandard"><Vector Name="_parameters">'
        '<MaterialParameterTexture StringItemID="_baseColorTexture" ItemID="7" _name="_baseColorTexture" Index="0">'
        '<ResourceReferencePath_ITexture Name="_value" _path="Character/Texture/Blade.dds"/></MaterialParameterTexture>'
        '<MaterialParameterTexture StringItemID="_normalTexture" ItemID="10" _name="_normalTexture" Index="1">'
        '<ResourceReferencePath_ITexture Name="_value" _path="character/texture/gold_blade.dds"/></MaterialParameterTexture>'
        '</Vector></Material></SkinnedMeshMaterialWrapper></ModelProperty>'
        '<ModelProperty Index="1"><SkinnedMeshMaterialWrapper _subMeshName="Blade">'
        '<Material Name="_resourceMaterial" _materialName="SkinnedMeshStandard"><Vector Name="_parameters">'
        '<MaterialParameterTexture StringItemID="_baseColorTexture" ItemID="7" _name="_baseColorTexture" Index="0">'
        '<ResourceReferencePath_ITexture Name="_value" _path="character/texture/blade.dds"/></MaterialParameterTexture>'
        '</Vector></Material></SkinnedMeshMaterialWrapper></ModelProperty>'
    ).encode("utf-8")

    snapshot_entries = {
        "character/model/stock.pac": SimpleNamespace(path="character/model/stock.pac", kind="pac"),
        "character/texture/stock_base.dds": SimpleNamespace(path="character/texture/stock_base.dds", kind="dds"),
        "character/modelproperty/stock.pac_xml": SimpleNamespace(path="character/modelproperty/stock.pac_xml", kind="pac_xml"),
    }
    added_records = []

    class _FakePlanner:
        new_stem = "cd_custom_01"
        texture_override_files = {}
        snapshot = SimpleNamespace(
            has_entry=lambda p: p.replace("\\", "/").casefold() in snapshot_entries,
            entry=lambda p: snapshot_entries[p.replace("\\", "/").casefold()],
            payload=lambda p: (
                '<ModelProperty Index="0"><SkinnedMeshMaterialWrapper _subMeshName="Blade">'
                '<Material Name="_resourceMaterial" _materialName="SkinnedMeshStandard"><Vector Name="_parameters">'
                '<MaterialParameterTexture StringItemID="_baseColorTexture" ItemID="7" _name="_baseColorTexture" Index="0">'
                '<ResourceReferencePath_ITexture Name="_value" _path="character/texture/stock_base.dds"/></MaterialParameterTexture>'
                '</Vector></Material></SkinnedMeshMaterialWrapper></ModelProperty>'
            ).encode("utf-8"),
        )
        family = SimpleNamespace(model_stem="old_weapon")
        model = SimpleNamespace(side_files={
            "character/texture/blade.dds": dds_a,
            "character/texture/gold_blade.dds": dds_b,
        })

        def add(self, template_entry, path, data, note):
            added_records.append((template_entry.path, path, note))

    planner = _FakePlanner()
    # H3: _rewrite_pac_xml_texture_paths avoids substring collision between blade.dds and gold_blade.dds & preserves BOM
    tex_map = _Planner._texture_renames(planner)
    tex_paths = {
        "character/texture/blade.dds": "character/texture/cd_custom_01_blade.dds",
        "character/texture/gold_blade.dds": "character/texture/cd_custom_01_gold_blade.dds",
    }
    renamed_bytes = _Planner._rewrite_pac_xml_texture_paths(planner, sidecar_xml, tex_paths, tex_map)
    assert renamed_bytes.startswith(b"\xef\xbb\xbf")
    renamed_text = renamed_bytes.decode("utf-8-sig")
    assert "character/texture/cd_custom_01_blade.dds" in renamed_text
    assert "character/texture/cd_custom_01_gold_blade.dds" in renamed_text
    assert "cd_custom_01_cd_custom_01" not in renamed_text
    assert "gold_cd_custom_01" not in renamed_text

    # H2 + L2: apply_texture_overrides works post-rename, prefers .dds template over .pac, preserves ItemID="10", and doesn't inject into Variant 1
    pre_rename = {v.casefold(): k for k, v in tex_paths.items()}
    dds_tpl = _Planner._dds_template_entry(
        planner,
        "character/model/stock.pac",
        [SimpleNamespace(path="character/modelproperty/stock.pac_xml", exists=True)],
    )
    assert dds_tpl.path == "character/texture/stock_base.dds"
    overridden_bytes, applied = apply_texture_overrides(
        planner,
        renamed_bytes,
        [("Blade", "_normalTexture", digest)],
        pre_rename_paths=pre_rename,
        fallback_template=dds_tpl,
    )
    assert applied == {("blade", "_normalTexture")}
    assert added_records and added_records[0][0] == "character/texture/stock_base.dds"
    assert overridden_bytes.startswith(b"\xef\xbb\xbf")
    v_blocks = ET.fromstring("<r>" + overridden_bytes.decode("utf-8-sig") + "</r>").findall("ModelProperty")
    v0_nrm = v_blocks[0].find(".//MaterialParameterTexture[@_name='_normalTexture']")
    assert v0_nrm is not None and v0_nrm.get("ItemID") == "10"
    assert v_blocks[1].find(".//MaterialParameterTexture[@_name='_normalTexture']") is None


# ---------------------------------------------------------------------------
# H4 + H11 + L1: Multi-variant isolation, Plain PBR atlas _sp without matte clamp, BOM
# ---------------------------------------------------------------------------


def test_h4_h11_l1_multivariant_isolation_atlas_sp_and_bom(tmp_path: Path) -> None:
    dds_valid = _make_dds(tmp_path, "valid", (128, 128, 128, 255))

    def _sidecar_variants(v0_shader: str, v0_tex: str, v1_tex: str) -> bytes:
        return (
            '\ufeff<ModelProperty Index="0"><SkinnedMeshMaterialWrapper _subMeshName="Blade">'
            f'<Material Name="_resourceMaterial" _materialName="{v0_shader}"><Vector Name="_parameters">'
            f'<MaterialParameterTexture StringItemID="_baseColorTexture" ItemID="7" _name="_baseColorTexture" Index="0">'
            f'<ResourceReferencePath_ITexture Name="_value" _path="{v0_tex}"/></MaterialParameterTexture>'
            '<MaterialParameterTexture StringItemID="_emissiveIntensityTexture" ItemID="1638159983050750" _name="_emissiveIntensityTexture" Index="1">'
            f'<ResourceReferencePath_ITexture Name="_value" _path="{v0_tex.replace(".dds", "_e.dds")}"/></MaterialParameterTexture>'
            '</Vector></Material></SkinnedMeshMaterialWrapper></ModelProperty>'
            '<ModelProperty Index="1"><SkinnedMeshMaterialWrapper _subMeshName="Blade">'
            f'<Material Name="_resourceMaterial" _materialName="{v0_shader}"><Vector Name="_parameters">'
            f'<MaterialParameterTexture StringItemID="_baseColorTexture" ItemID="7" _name="_baseColorTexture" Index="0">'
            f'<ResourceReferencePath_ITexture Name="_value" _path="{v1_tex}"/></MaterialParameterTexture>'
            '<MaterialParameterTexture StringItemID="_emissiveIntensityTexture" ItemID="1638159983050750" _name="_emissiveIntensityTexture" Index="1">'
            f'<ResourceReferencePath_ITexture Name="_value" _path="{v1_tex.replace(".dds", "_e.dds")}"/></MaterialParameterTexture>'
            '</Vector></Material></SkinnedMeshMaterialWrapper></ModelProperty>'
        ).encode("utf-8")

    # H4: mesh_emission preserves separate variant emissive textures & UTF-8 BOM
    state = MeshReplacementState(
        "character/model/weapon.pac",
        "0" * 64,
        (ReplacementPart("Blade", 0, emission=EmissionChoice(color=(1.0, 0.5, 0.0), intensity=2.0)),),
        dependencies=(
            ReplacementFile("character/modelproperty/weapon.pac_xml", _sidecar_variants("SkinnedMeshStandard", "character/texture/v0.dds", "character/texture/v1.dds")),
        ),
    )
    out_files = build_emission_files(
        state,
        SimpleNamespace(format="pac", submeshes=[SimpleNamespace(name="Blade", material="Blade")]),
        (),
    )
    xml_out_bytes = out_files[0].data
    assert xml_out_bytes.startswith(b"\xef\xbb\xbf")
    v_props = ET.fromstring("<r>" + xml_out_bytes.decode("utf-8-sig") + "</r>").findall("ModelProperty")
    v0_e = v_props[0].find(".//MaterialParameterTexture[@_name='_emissiveIntensityTexture']/ResourceReferencePath_ITexture").get("_path")
    v1_e = v_props[1].find(".//MaterialParameterTexture[@_name='_emissiveIntensityTexture']/ResourceReferencePath_ITexture").get("_path")
    assert v0_e == "character/texture/v0_e.dds"
    assert v1_e == "character/texture/v1_e.dds"

    # H4: route_plain_pbr isolates Variant 0 and Variant 1 + H11 atlas _sp preserves low roughness / high metalness + L1 BOM
    @dataclass(frozen=True)
    class _ModelFilesStub:
        pac_data: bytes
        side_files: dict[str, bytes]
        material_route: str = ""
        notes: tuple[str, ...] = ()
        warnings: tuple[str, ...] = ()
        palette_extension: object = None
        skeleton_edit: object = None
        cloth_painted: bool = False
        cloth_profile: object = None

    part_mr = tmp_path / "shiny_metallicRoughness.png"
    Image.new("RGBA", (8, 8), (255, 25, 230, 255)).save(part_mr)  # roughness~0.10, metallic~0.90
    atlas_source = SourceMaterialTextures(
        name="Blade",
        atlas_section=SimpleNamespace(
            target_submesh_name="Blade",
            atlas_padding=0,
            atlas_rects=(SimpleNamespace(source_material_name="ShinyMetal", x=0.0, y=0.0, width=1.0, height=1.0),),
        ),
        atlas_sources=(SourceMaterialTextures(name="ShinyMetal", material=part_mr, roughness_factor=1.0, metallic_factor=1.0),),
    )
    builder_matte_mask = _make_dds(tmp_path, "builder_mask", (255, 248, 0, 255))
    plain_files = _ModelFilesStub(
        pac_data=b"PAC",
        side_files={
            "character/modelproperty/weapon.pac_xml": (
                '\ufeff<ModelProperty Index="0"><SkinnedMeshMaterialWrapper _subMeshName="Blade">'
                '<Material Name="_resourceMaterial" _materialName="SkinnedMeshStandard_Ver2"><Vector Name="_parameters">'
                '<MaterialParameterTexture StringItemID="_overlayColorTexture" ItemID="1" _name="_overlayColorTexture" Index="0">'
                '<ResourceReferencePath_ITexture Name="_value" _path="character/texture/v0.dds"/></MaterialParameterTexture>'
                '<MaterialParameterTexture StringItemID="_detailMaskTexture" ItemID="2838988925698046" _name="_detailMaskTexture" Index="1">'
                '<ResourceReferencePath_ITexture Name="_value" _path="character/texture/builder_mask.dds"/></MaterialParameterTexture>'
                '</Vector></Material></SkinnedMeshMaterialWrapper></ModelProperty>'
                '<ModelProperty Index="1"><SkinnedMeshMaterialWrapper _subMeshName="Blade">'
                '<Material Name="_resourceMaterial" _materialName="SkinnedMeshStandard_Ver2"><Vector Name="_parameters">'
                '<MaterialParameterTexture StringItemID="_overlayColorTexture" ItemID="1" _name="_overlayColorTexture" Index="0">'
                '<ResourceReferencePath_ITexture Name="_value" _path="character/texture/v1.dds"/></MaterialParameterTexture>'
                '<MaterialParameterTexture StringItemID="_detailMaskTexture" ItemID="2838988925698046" _name="_detailMaskTexture" Index="1">'
                '<ResourceReferencePath_ITexture Name="_value" _path="character/texture/builder_mask.dds"/></MaterialParameterTexture>'
                '</Vector></Material></SkinnedMeshMaterialWrapper></ModelProperty>'
            ).encode("utf-8"),
            "character/texture/v0.dds": dds_valid,
            "character/texture/v1.dds": dds_valid,
            "character/texture/builder_mask.dds": builder_matte_mask,
        },
    )
    routed = route_plain_pbr(plain_files, sources={"blade": atlas_source})
    out_xml_bytes = routed.files.side_files["character/modelproperty/weapon.pac_xml"]
    assert out_xml_bytes.startswith(b"\xef\xbb\xbf")
    out_props = ET.fromstring("<r>" + out_xml_bytes.decode("utf-8-sig") + "</r>").findall("ModelProperty")
    v0_base = out_props[0].find(".//MaterialParameterTexture[@_name='_baseColorTexture']/ResourceReferencePath_ITexture").get("_path")
    v1_base = out_props[1].find(".//MaterialParameterTexture[@_name='_baseColorTexture']/ResourceReferencePath_ITexture").get("_path")
    assert v0_base == "character/texture/v0.dds"
    assert v1_base == "character/texture/v1.dds"
    sp_path = out_props[0].find(".//MaterialParameterTexture[@_name='_materialTexture']/ResourceReferencePath_ITexture").get("_path")
    assert sp_path in routed.files.side_files and sp_path != "character/texture/builder_mask.dds"
    with open_image_with_dds_fallback(routed.files.side_files[sp_path], slot_kind="material") as sp_im:
        px = sp_im.convert("RGB").getpixel((sp_im.width // 2, sp_im.height // 2))
        assert px[1] < 80 and px[2] > 200  # Not clamped to 240 matte!

    # L1: copy_dye_materials preserves UTF-8 BOM on target
    donor_dye = (
        '<ModelProperty Index="0"><SkinnedMeshMaterialWrapper _subMeshName="Blade">'
        '<Material Name="_resourceMaterial" _materialName="SkinnedMeshStandard_Ver2"><Vector Name="_parameters">'
        '<MaterialParameterTexture StringItemID="_colorBlendingMaskTexture" ItemID="3936485985222654" _name="_colorBlendingMaskTexture" Index="0">'
        '<ResourceReferencePath_ITexture Name="_value" _path="character/texture/donor_ma.dds"/></MaterialParameterTexture>'
        '<MaterialParameterColor StringItemID="_dyeingColor" ItemID="1" _name="_dyeingColor" _value="#ffffffff" Index="1"/>'
        '</Vector></Material></SkinnedMeshMaterialWrapper></ModelProperty>'
    ).encode("utf-8")
    target_bom = b"\xef\xbb\xbf" + donor_dye
    dyed_out = copy_dye_materials(
        target_bom,
        donor_dye,
        [SimpleNamespace(target_submesh="Blade", source_submesh="Blade", mask_path="")],
        {},
    )
    assert dyed_out.startswith(b"\xef\xbb\xbf")


def test_normal_space_confidence_and_raw_dds_fallback_preserve_y(tmp_path: Path, monkeypatch) -> None:
    from cdmw.core import texture_native

    obj_neutral = tmp_path / "Armor_Normal.png"
    obj_ogl = tmp_path / "Armor_Normal_OpenGL.png"
    gltf_neutral = tmp_path / "normal.png"
    gltf_dx = tmp_path / "normal_DirectX.png"
    for p in (obj_neutral, obj_ogl, gltf_neutral, gltf_dx):
        Image.new("RGBA", (4, 4), (128, 220, 255, 255)).save(p)

    def _grouped(path: Path, confidence: str):
        sm = SubMesh(name="Armor", material="Armor", vertices=[(0, 0, 0)], faces=[(0, 0, 0)])
        sm.preview_material_texture_inputs = (
            PreviewMaterialTextureInput(
                slot_kind="normal",
                source_texture_path=str(path),
                preview_texture_path=str(path),
                semantic_subtype="normal",
                confidence=confidence,
                material_name="Armor",
            ),
        )
        mesh = SimpleNamespace(submeshes=[sm])
        return group_replacement_texture_sets((path,), obj_mesh=mesh)["armor"].slots["normal"].normal_space

    assert _grouped(obj_neutral, "obj_mtl") == ""
    assert _grouped(obj_ogl, "obj_mtl") == "green_up"
    assert _grouped(gltf_neutral, "gltf") == "green_up"
    assert _grouped(gltf_dx, "gltf") == "directx"

    # open_image_with_dds_fallback must pass normal_space="directx" to avoid flipping green on raw reads
    fake_dds = tmp_path / "test_raw_n.dds"
    fake_dds.write_bytes(b"DDS " + b"\x00" * 124)
    seen_calls = []

    def _fake_decode(dds_path, output_png_path, **kwargs):
        seen_calls.append(kwargs)
        Image.new("RGBA", (4, 4), (128, 200, 255, 255)).save(output_png_path)
        return {"status": "decoded"}

    monkeypatch.setattr(texture_native, "decode_dds_preview_with_directxtex", _fake_decode)
    with texture_native.open_image_with_dds_fallback(fake_dds, temp_dir=tmp_path, slot_kind="normal") as im:
        assert im.convert("RGB").getpixel((0, 0))[1] == 200
    assert seen_calls and seen_calls[0].get("normal_space") == "directx"
    seen_calls.clear()
    with texture_native.open_image_with_dds_fallback(fake_dds.read_bytes(), temp_dir=tmp_path, slot_kind="normal") as im:
        assert im.convert("RGB").getpixel((0, 0))[1] == 200
    assert seen_calls and seen_calls[0].get("normal_space") == "directx"
