"""Focused Wave 4B regression tests for combiner, resolvers, contracts, and packages."""
from __future__ import annotations

import json
import math
import random
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QImage

from cdmw.core.archive_model_texture_semantics import (
    _append_model_preview_material_input,
    _infer_model_preview_texture_slot,
)
from cdmw.core.archive_model_texture_sidecar_attach import _model_texture_semantic_priority
from cdmw.core.dds_native import inspect_dds_native
from cdmw.core.texture_native import encode_dds_with_directxtex
from cdmw.domain.material_layer_uv import (
    pac_blend_layer_surface,
    pac_blend_layer_uv_transform,
    pac_grime_blend_bytes,
    pac_scratch_bytes,
)
from cdmw.models import (
    ModelPreviewMesh,
    PreparedModelPreviewBatch,
    PreviewMaterialParameterInput,
    PreviewMaterialTextureInput,
)
from cdmw.modding.material_replacer import ReplacementTextureSlot, TextureReplacementReport
from cdmw.modding.material_texture_payloads import _build_texture_payload
from cdmw.rendering import material_combiner_images, material_combiner_support_maps
from cdmw.rendering.crimson_shader_registry import (
    normalize_shader_family,
    parameter_channel_suffix,
)
from cdmw.rendering.material_channels import _packed_material_channels
from cdmw.rendering.material_combiner_decode import (
    _decode_mode_for_input,
    _material_decode_output_flags,
    decode_material_sample,
)
from cdmw.rendering.material_combiner_rules import (
    _byte4_channels,
    _layer_channel,
    _layer_tint,
    _material_layer_mask_for_input,
    _material_parameter_channel_hint,
)
from cdmw.rendering.native_preview_material_contract import (
    _batch_has_authoritative_family_material_response,
    _native_material_hints_for_batch,
    _preview_material_authority_fields,
)
from cdmw.services.mesh_dotnet_material_bindings import _native_material_texture_input
from cdmw.services.mesh_dotnet_material_channels import _dotnet_material_channel_components
from cdmw.services.mesh_dotnet_material_package import (
    _material_synthesis_result,
    _normalized_support_channel,
)


def test_h1_scratch_parameters_do_not_pollute_scalar_hints_or_native_contract() -> None:
    scratch_param = PreviewMaterialParameterInput(
        parameter_kind="byte4",
        parameter_name="_scratchMetallic",
        value="2139062143",  # 0x7F7F7F7F: signed delta 0
    )
    scratch_rough = PreviewMaterialParameterInput(
        parameter_kind="byte4",
        parameter_name="_scratchRoughness",
        value="2139062143",
    )
    tex_input = PreviewMaterialTextureInput(
        slot_kind="material",
        parameter_name="_materialTexture",
        source_texture_path="character/texture/cloth_sp.dds",
        shader_family="SkinnedMeshStandard_Ver2",
        material_parameters=(scratch_param, scratch_rough),
    )
    assert _material_parameter_channel_hint(tex_input, "r", "metallic", "metalness") == 0.0
    assert _material_parameter_channel_hint(tex_input, "r", "roughness") == 0.0
    assert _material_parameter_channel_hint(tex_input, "r", "scratchmetallic") == pytest.approx(127 / 255.0)

    batch = PreparedModelPreviewBatch(
        material_name="CD_PHM_00_Cloth_0001",
        preview_material_texture_inputs=(tex_input,),
    )
    hints = _native_material_hints_for_batch(batch)
    assert hints["metalness_hint_present"] is False
    assert hints["metalness"] == 0.0
    assert hints["roughness_hint_present"] is False
    assert hints["roughness"] == 0.0


def test_h3_skin_sp_and_shader_family_channel_components() -> None:
    ao, roughness, metalness, specular = decode_material_sample(
        72 / 255.0, 164 / 255.0, 250 / 255.0, 1.0, "skin_material"
    )
    assert ao == pytest.approx(72 / 255.0)
    assert roughness == pytest.approx(164 / 255.0)
    assert metalness == 0.0
    assert specular == pytest.approx(0.04)

    skin_source = SimpleNamespace(
        preview_sidecar_shader_family="SkinnedMeshSkin",
        preview_material_texture_subtype="specular",
        preview_material_texture_packed_channels=(),
        preview_material_texture_inputs=(
            PreviewMaterialTextureInput(
                slot_kind="material",
                parameter_name="_materialTexture",
                source_texture_path="skin_sp.dds",
                semantic_type="material",
                semantic_subtype="specular",
                shader_family="SkinnedMeshSkin",
            ),
        ),
    )
    assert _dotnet_material_channel_components(skin_source) == {
        "occlusion": "r",
        "roughness": "g",
    }

    hair_source = SimpleNamespace(
        preview_sidecar_shader_family="SkinnedMeshHair",
        preview_material_texture_subtype="specular",
        preview_material_texture_packed_channels=(),
        preview_material_texture_inputs=(),
    )
    assert _dotnet_material_channel_components(hair_source) == {"roughness": "g"}

    std_source = SimpleNamespace(
        preview_sidecar_shader_family="SkinnedMeshStandard_Ver2",
        preview_material_texture_subtype="specular",
        preview_material_texture_packed_channels=(),
        preview_material_texture_inputs=(),
    )
    assert _dotnet_material_channel_components(std_source) == {
        "roughness": "g",
        "metallic": "b",
    }

    combined = SimpleNamespace(
        occlusion_source="",
        roughness_source="rough.png",
        metalness_source="",
        specular_source="spec.png",
        decode_modes=("skin_material",),
        outputs=("roughness", "specular"),
        notes=(),
        texture_flip_vertical=False,
        base_note="",
    )
    channels, _metadata, _gen = _material_synthesis_result(
        combined,
        raw_channels={"material": "skin_sp.dds", "metallic": "skin_sp.dds", "roughness": "skin_sp.dds"},
        inputs=(),
        raw_contract={},
        output_dir=Path("nonexistent_dir"),
        deferred_raw_channel_labels={},
        decoded_preview_input_count=1,
        decode_diagnostics={},
        base_alpha_summary={},
    )
    assert "metallic" not in channels


def test_h4_direct_material_response_fur_and_untagged_ma() -> None:
    ao, roughness, metalness, specular = decode_material_sample(
        0.0, 0.20, 0.85, 1.0, "material_response"
    )
    assert ao == 1.0
    assert roughness == pytest.approx(0.20)
    assert metalness == pytest.approx(0.85)
    assert specular == pytest.approx(0.04 + 0.84 * 0.85)

    ao2, r2, m2, s2 = decode_material_sample(0.0, 0.25, 0.0, 1.0, "static_multitextured_material")
    assert (ao2, r2, m2, s2) == pytest.approx((1.0, 0.25, 0.0, 0.04))

    fur_item = PreviewMaterialTextureInput(
        slot_kind="material",
        parameter_name="_materialTexture",
        shader_family="SkinnedMeshFur",
        source_texture_path="fur_sp.dds",
    )
    assert _decode_mode_for_input(fur_item) != "hair_material"

    ma_item = PreviewMaterialTextureInput(
        slot_kind="material",
        parameter_name="",
        source_texture_path="armor_ma.dds",
    )
    assert _decode_mode_for_input(ma_item) == "color_blending_mask"
    assert _material_decode_output_flags("color_blending_mask") == (False, False, False, False)


def test_h5_h6_m3_archive_texture_resolver_and_h10_sidecar_kind() -> None:
    assert callable(_model_texture_semantic_priority)
    assert _infer_model_preview_texture_slot("detail_d.dds", semantic_hint="_detailDiffuseMaskR") == "base"
    assert _infer_model_preview_texture_slot("dir.dds", semantic_hint="_ssdmHairDirectionTexture") != "height"

    mesh = ModelPreviewMesh(material_name="Mat")
    rich = PreviewMaterialTextureInput(
        slot_kind="material",
        parameter_name="_materialTexture",
        source_texture_path="blade_sp.dds",
        preview_texture_path="blade_sp.png",
        shader_family="SkinnedMeshStandard_Ver2",
    )
    bare = PreviewMaterialTextureInput(
        slot_kind="material",
        parameter_name="",
        source_texture_path="blade_sp.dds",
        preview_texture_path="blade_sp.png",
        shader_family="",
    )
    assert _append_model_preview_material_input(mesh, rich) is True
    assert _append_model_preview_material_input(mesh, bare) is False
    assert len(mesh.preview_material_texture_inputs) == 1

    mesh2 = ModelPreviewMesh(material_name="Mat2")
    assert _append_model_preview_material_input(mesh2, bare) is True
    assert _append_model_preview_material_input(mesh2, rich) is True
    assert len(mesh2.preview_material_texture_inputs) == 1
    assert mesh2.preview_material_texture_inputs[0].parameter_name == "_materialTexture"

    pami_item = _native_material_texture_input(
        {
            "slot": "base",
            "parameter": "_baseColorTexture",
            "path": "a_d.dds",
            "sidecar_kind": ".pami",
            "source_authority": "exact_sidecar",
            "relation_confidence": "authoritative",
            "owner_slot_index": 0,
        },
    )
    assert pami_item is not None
    assert pami_item.sidecar_kind == "pami"


def test_h7_m2_l1_l2_m7_shader_registry_rules_contract_and_channels() -> None:
    assert normalize_shader_family("SkinnedMeshSail_Ver2") == "cloth_v2"
    assert normalize_shader_family("SkinnedMeshTear") == "tear"

    for neutral_param in ("_baseColor", "_overlayColor", "_specular", "_alpha", "_detailLayer", "_hairColor"):
        assert parameter_channel_suffix(neutral_param) == "", neutral_param
    assert parameter_channel_suffix("_detailDiffuseMaskR") == "r"
    assert parameter_channel_suffix("_tintColorG") == "g"
    assert parameter_channel_suffix("detailmaskb") == "b"

    assert _layer_channel(PreviewMaterialTextureInput(parameter_name="_baseColor")) == ""
    assert _layer_channel(PreviewMaterialTextureInput(parameter_name="_detailDiffuseMaskG")) == "g"

    # L1-Py hex parsing
    assert _byte4_channels("0x00FF0080")[0] == pytest.approx(0x80 / 255.0)
    assert pac_scratch_bytes((("_scratchMetallic", "0x00FF007F"),), "r") == (127, 0x7F)
    assert pac_grime_blend_bytes(
        (
            ("_grimeBlendingOpacityParameter", "0x00FF1020"),
            ("_grimeBlendingParameterR", "0x803F3F00"),
        ),
        "r",
    ) == (0x20, 0x10, 0x80)
    flags, _ = pac_blend_layer_surface((("_colorBlendingFlag", "0x00007000"),))
    assert flags == 7
    _ = pac_blend_layer_uv_transform((("_colorBlendingOptionBitFlag", "0x0"),))

    # H7 detailMaterial prefers _colorBlendingMaskTexture over _detailMaskTexture
    detail_mat = PreviewMaterialTextureInput(slot_kind="material", parameter_name="_detailMaterialMaskG", source_texture_path="det_sp.dds")
    detail_mask = PreviewMaterialTextureInput(slot_kind="mask", parameter_name="_detailMaskTexture", source_texture_path="scratch.dds")
    color_blend = PreviewMaterialTextureInput(slot_kind="mask", parameter_name="_colorBlendingMaskTexture", source_texture_path="cbm_ma.dds")
    chosen, chan, label = _material_layer_mask_for_input(detail_mat, (detail_mask, color_blend, detail_mat))
    assert chosen is color_blend
    assert (chan, label) == ("g", "detail:g")

    # M7.1 grime tint precedence
    grime_item = PreviewMaterialTextureInput(
        layer_role="grime",
        layer_channel="r",
        material_parameters=(
            PreviewMaterialParameterInput(parameter_name="_scratchTintColorR", color_value=(0.1, 0.2, 0.3, 1.0)),
            PreviewMaterialParameterInput(parameter_name="_tintColorR", color_value=(0.8, 0.7, 0.6, 1.0)),
        ),
    )
    assert _layer_tint(grime_item)[:3] == pytest.approx((0.8, 0.7, 0.6))

    # M7.2 neutral emissive fallback
    emissive_rgb, _auth = _preview_material_authority_fields({}, None)
    assert emissive_rgb == (1.0, 1.0, 1.0)

    # M7.3 _colorBlendingMaskTexture *_ma must not promote to authoritative material_response
    cloth_batch = PreparedModelPreviewBatch(
        material_name="CD_PHM_00_Cloth_0001_Armor",
        preview_material_texture_inputs=(
            PreviewMaterialTextureInput(
                slot_kind="mask",
                parameter_name="_colorBlendingMaskTexture",
                source_texture_path="cd_phm_00_cloth_0001_ma.dds",
                binding_authority="exact_sidecar",
            ),
        ),
    )
    assert _batch_has_authoritative_family_material_response(cloth_batch, source_path="armor/cloth_0001.pac") is False

    # M7.6 & M7.7
    packed = _packed_material_channels({
        "dds_textures": {
            "material": {
                "source_path": "blade_sp.dds",
                "packed_channels": "g=roughness,b=metalness",
            }
        }
    })
    assert set(packed) == {"roughness", "metalness"}
    skin_packed = _packed_material_channels({
        "dds_textures": {
            "material": {
                "source_path": "skin_sp.dds",
                "packed_channels": "r=occlusion,g=roughness",
            }
        }
    })
    assert set(skin_packed) == {"ao", "roughness"}
    assert _normalized_support_channel("g=roughness") == "roughness"
    assert _normalized_support_channel("b=metalness") == "metallic"
    assert _normalized_support_channel("r=ao") == "occlusion"


def test_h9_replacement_preserves_srgb_on_alpha_and_technical_upgrades(tmp_path: Path) -> None:
    src_png = tmp_path / "base.png"
    Image.new("RGBA", (16, 16), (120, 90, 60, 180)).save(src_png)

    bc1_srgb_tpl = tmp_path / "tpl_bc1_srgb.dds"
    assert encode_dds_with_directxtex(src_png, bc1_srgb_tpl, dds_format="BC1_UNORM_SRGB", width=16, height=16, mip_count=5)
    tpl_bytes = bc1_srgb_tpl.read_bytes()
    out_blend = _build_texture_payload(
        ReplacementTextureSlot("Mat", "base", src_png, alpha_mode="BLEND"),
        target_entry=SimpleNamespace(path="character/texture/mat_d.dds"),
        read_original_texture_bytes=lambda _e: tpl_bytes,
        original_texture_source_path=lambda _e: bc1_srgb_tpl,
        report=TextureReplacementReport(),
        on_log=None,
    )
    assert inspect_dds_native(out_blend).format_name == "BC3_UNORM_SRGB"

    src_dds = tmp_path / "src_bc7_srgb.dds"
    assert encode_dds_with_directxtex(src_png, src_dds, dds_format="BC7_UNORM_SRGB", width=16, height=16, mip_count=1)
    bc4_tpl = tmp_path / "tpl_bc4.dds"
    assert encode_dds_with_directxtex(src_png, bc4_tpl, dds_format="BC4_UNORM", width=16, height=16, mip_count=5)
    bc4_bytes = bc4_tpl.read_bytes()
    out_bc7 = _build_texture_payload(
        ReplacementTextureSlot("Mat", "base", src_dds, alpha_mode="OPAQUE"),
        target_entry=SimpleNamespace(path="character/texture/mat_h.dds"),
        read_original_texture_bytes=lambda _e: bc4_bytes,
        original_texture_source_path=lambda _e: bc4_tpl,
        report=TextureReplacementReport(),
        on_log=None,
    )
    assert inspect_dds_native(out_bc7).format_name == "BC7_UNORM_SRGB"


def test_m6_l4_linear_albedo_parity_and_green_up_normal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rng = random.Random(19)
    base_img = QImage(17, 13, QImage.Format.Format_RGBA8888)
    layer_img = QImage(17, 13, QImage.Format.Format_RGBA8888)
    mask_img = QImage(17, 13, QImage.Format.Format_RGBA8888)
    for y in range(13):
        for x in range(17):
            base_img.setPixelColor(x, y, QColor(rng.randrange(256), rng.randrange(256), rng.randrange(256), 255))
            layer_img.setPixelColor(x, y, QColor(rng.randrange(256), rng.randrange(256), rng.randrange(256), 255))
            mask_img.setPixelColor(x, y, QColor(rng.randrange(256), rng.randrange(256), rng.randrange(256), 255))

    def _run_blend():
        return material_combiner_images._apply_albedo_selector_dye(
            base_img.copy(),
            mask_img,
            ((0.8, 0.3, 0.2, 1.0), (0.2, 0.7, 0.4, 1.0), (0.3, 0.4, 0.9, 1.0)),
            17, 13, QImage.Format.Format_RGBA8888, False, None,
        )[0]

    vec_res = _run_blend().convertToFormat(QImage.Format.Format_RGBA8888)
    monkeypatch.setattr(material_combiner_images, "_blend_selector_tints", lambda *a, **kw: None)
    sca_res = _run_blend().convertToFormat(QImage.Format.Format_RGBA8888)
    assert bytes(vec_res.constBits())[: vec_res.sizeInBytes()] == bytes(sca_res.constBits())[: sca_res.sizeInBytes()]

    # L4: green_up base & layer normal must not invert green channel
    green_up_png = tmp_path / "gl_normal.png"
    n_img = QImage(4, 4, QImage.Format.Format_RGBA8888)
    n_img.fill(QColor(128, 220, 220, 255))
    assert n_img.save(str(green_up_png), "PNG")
    mask_png = tmp_path / "mask.png"
    m_img = QImage(4, 4, QImage.Format.Format_RGBA8888)
    m_img.fill(QColor(255, 255, 255, 255))
    assert m_img.save(str(mask_png), "PNG")
    base_gl = PreviewMaterialTextureInput(
        slot_kind="normal", parameter_name="_normalTexture",
        preview_texture_path=str(green_up_png), semantic_type="normal", normal_space="green_up",
    )
    layer_gl = PreviewMaterialTextureInput(
        slot_kind="normal", parameter_name="_detailNormalMaskR",
        preview_texture_path=str(green_up_png), semantic_type="normal", layer_role="detail",
        layer_channel="r", binding_disposition="layer_only", normal_space="green_up",
    )
    mask_in = PreviewMaterialTextureInput(
        slot_kind="mask", parameter_name="_colorBlendingMaskTexture",
        preview_texture_path=str(mask_png), semantic_type="mask", layer_role="color",
        binding_disposition="layer_only",
    )
    out_url, _str, _roles, _err = material_combiner_support_maps._generate_synthesized_normal_map(
        (base_gl, layer_gl),
        {"color": mask_in},
        tmp_path / "norm_out",
        "gl",
        flip_vertical=False,
        max_dimension=32,
    )
    assert out_url
    from PySide6.QtCore import QUrl
    out_norm = QImage(QUrl(out_url).toLocalFile())
    assert out_norm.pixelColor(0, 0).green() > 200


def test_l5_m75_m9_height_cap_and_nonnegative_height_scale() -> None:
    from cdmw.services.mesh_rust_preview_package import _preview_core_nonnegative_float

    assert _preview_core_nonnegative_float(2.5) == pytest.approx(2.5)
    assert _preview_core_nonnegative_float(-1.0) == 0.0
