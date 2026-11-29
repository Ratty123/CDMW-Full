from __future__ import annotations

import ast
import copy
import hashlib
import json
import math
import struct
from pathlib import Path

import pytest

from cdmw.models import ModelPreviewData, ModelPreviewMesh
from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
from cdmw.services.mesh_rust_contract import (
    RUST_MESH_RENDERER,
    RUST_PREVIEW_BACKEND,
    RUST_PREVIEW_PACKAGE,
    RUST_PREVIEW_PROTOCOL,
    RUST_PREVIEW_REQUIRED_CAPABILITIES,
)
from cdmw.services.mesh_rust_preview_cache import (
    RUST_PREVIEW_CACHE_SCHEMA,
    build_or_lookup_rust_preview_package,
    build_or_lookup_rust_preview_package_from_model,
    rust_preview_package_cache_root,
)
from cdmw.services.mesh_rust_preview_package import (
    build_rust_preview_package,
    build_rust_preview_package_from_preview_core,
    rust_preview_package_from_path,
    semantic_initial_view,
    validate_rust_preview_package,
)
from cdmw.ui.preview.rust_host import RustPreviewHostFrame
from cdmw.ui.preview.rust_session import RustPreviewSessionController


ROOT = Path(__file__).resolve().parents[1]

PRODUCTION_HOST_OWNERS = (
    "cdmw/ui/archive_browser/preview_layout.py",
    "cdmw/ui/archive_browser/reference_preview.py",
    "cdmw/ui/archive_browser/material_sidecar_editor_dialog.py",
    "cdmw/ui/archive_browser/static_replacement_dialog_preview_shell.py",
    "cdmw/ui/archive_browser/attachment_safe_placement_dialog.py",
    "cdmw/ui/model_library/preview.py",
    "cdmw/ui/new_item/item_preview.py",
    "cdmw/ui/new_item/effect_placement_dialog.py",
)


def _triangle() -> ParsedMesh:
    submesh = SubMesh(
        name="triangle",
        material="test",
        vertices=[(-0.5, -0.5, 0.0), (0.5, -0.5, 0.0), (0.0, 0.5, 0.0)],
        normals=[(0.0, 0.0, 1.0)] * 3,
        uvs=[(0.0, 1.0), (1.0, 1.0), (0.5, 0.0)],
        faces=[(0, 1, 2)],
        vertex_count=3,
        face_count=1,
    )
    return ParsedMesh(
        path="fixture://rust-preview-triangle.pac",
        format="pac",
        bbox_min=(-0.5, -0.5, 0.0),
        bbox_max=(0.5, 0.5, 0.0),
        submeshes=[submesh],
        total_vertices=3,
        total_faces=1,
        has_uvs=True,
    )


def _write_schema8_preview_core_fixture(
    tmp_path: Path,
) -> tuple[Path, bytes, bytes, bytes]:
    package = tmp_path / "preview-core"
    geometry = package / "geometry"
    geometry.mkdir(parents=True)
    center = (10.0, 20.0, 30.0)
    scale = 2.0
    source_positions = (
        (11.0, 20.0, 30.0),
        (10.0, 21.0, 30.0),
        (10.0, 20.0, 31.0),
    )
    records = []
    for corner, position in enumerate(source_positions):
        normalized = tuple((position[axis] - center[axis]) * scale for axis in range(3))
        records.append(
            struct.pack(
                "<23f",
                *normalized,
                0.0,
                0.0,
                1.0,
                0.64,
                0.64,
                0.56,
                float(corner == 1),
                float(corner == 2),
                1.0,
                0.0,
                0.0,
                0.0,
                1.0,
                0.0,
                0.0,
                0.0,
                1.0,
                float(corner == 0),
                float(corner == 1),
                float(corner == 2),
            )
        )
    geometry_bytes = b"".join(records)
    identity_bytes = b"".join(
        struct.pack("<2i", 0, source_index) for source_index in (7, 8, 9)
    )
    (geometry / "batch_000.bin").write_bytes(geometry_bytes)
    (geometry / "batch_000_identity.bin").write_bytes(identity_bytes)
    texture_bytes = b"DDS " + b"X" * 1024
    texture_path = tmp_path / "helmet_base.dds"
    texture_path.write_bytes(texture_bytes)
    (package / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": 8,
                "material_semantics_version": 10,
                "material_graph_version": 5,
                "material_conservation": {
                    "schema_version": 1,
                    "declared_parameter_count": 0,
                    "transported_parameter_count": 0,
                    "resolved_texture_count": 0,
                    "unresolved_texture_count": 0,
                    "conserved": True,
                    "findings": [],
                    "parameters": [],
                },
                "source_path": "character/helmet.pac",
                "format": "pac",
                "normalization_center": list(center),
                "normalization_scale": scale,
                "skeleton_overlay": {
                    "schema_version": 1,
                    "enabled": True,
                    "bones": [],
                },
                "batches": [
                    {
                        "index": 0,
                        "material_name": "helmet",
                        "vertex_file": "geometry/batch_000.bin",
                        "vertex_count": 3,
                        "editor_identity": {
                            "source_submesh_index": 4,
                            "source_local_submesh_index": 4,
                            "source_component_index": 0,
                            "identity_file": "geometry/batch_000_identity.bin",
                        },
                        "material_category": "metal",
                        "shader_family": "standard_v2",
                        "normal_y_policy": "preserve",
                        "alpha_mode": "opaque",
                        "roughness": 0.4,
                        "metalness": 0.8,
                        "base_color": [0.62, 0.62, 0.62],
                        "material_layers": [
                            {
                                "owner_wrapper_item_id": "fixture-wrapper-1",
                                "material_wrapper_index": 0,
                                "layer_role": "base",
                                "mask_channel": "r",
                                "source_parameter": "_baseColorTexture",
                                "mask_parameter": "",
                                "diffuse_source": str(texture_path),
                                "diffuse_archive_path": "character/texture/helmet_base.dds",
                                "weight": 1.0,
                                "tint": [1.0, 1.0, 1.0, 1.0],
                            }
                        ],
                        "dds_textures": {
                            "base": {
                                "slot": "base",
                                "source_path": str(texture_path),
                                "semantic_type": "albedo",
                                "shader_family": "standard_v2",
                            }
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return package, geometry_bytes, identity_bytes, texture_bytes


def test_layer_transforms_follow_wrapper_and_component_through_promotion(tmp_path: Path):
    from cdmw.domain.material_layer_uv import pac_layer_uv_transform
    from cdmw.services.mesh_rust_preview_promotion import promote_rust_preview_package_from_preview_core

    source, *_ = _write_schema8_preview_core_fixture(tmp_path)
    native = json.loads((source / "manifest.json").read_text())
    native["material_graph_version"] = 4  # Older native sources also upgrade to v5.
    base = native["batches"][0]["material_layers"][0]
    detail = dict(base, layer_role="detail", component_scope_id="piece-a",
                  source_parameter="_detailDiffuseMaskR")
    native["batches"][0]["material_layers"].extend([
        detail, dict(detail, layer_role="grime", mask_channel="g"),
    ])
    parameters = []
    for scope, owner, wrapper, value in (
        ("piece-a", "fixture-wrapper-1", 0, 13 | (13 << 8)),
        ("piece-b", "fixture-wrapper-1", 0, 26 | (26 << 8)),
        ("piece-a", "fixture-wrapper-2", 0, 18 | (18 << 8)),
        ("piece-a", "fixture-wrapper-1", 1, 255 | (255 << 8)),
    ):
        parameters.append(dict(component_scope_id=scope, owner_wrapper_item_id=owner,
                               material_wrapper_index=wrapper, parameter_name="_dyeingTransformProperty0",
                               integer_value=value))
    for name, value in (("_colorBlendingFlag", 10), ("_dyeingGlobalOpacity", 127)):
        parameters.append(dict(component_scope_id="piece-a", owner_wrapper_item_id="fixture-wrapper-1",
                               material_wrapper_index=0, parameter_name=name, integer_value=value))
    native["material_conservation"].update(parameters=parameters, declared_parameter_count=6,
                                           transported_parameter_count=6)
    (source / "manifest.json").write_text(json.dumps(native))
    direct = build_rust_preview_package_from_preview_core(
        source, output_package_dir=tmp_path / "direct", material_quality="direct")
    full = promote_rust_preview_package_from_preview_core(
        direct, source, source_manifest=native, output_package_dir=tmp_path / "full")
    for package in (direct, full):
        manifest = json.loads(package.manifest_path.read_text())
        graph = manifest["preview_core_material_graph"]
        assert graph["graph_version"] == manifest["material_contract"]["graph_version"] == 5
        layers = graph["materials"][0]["layers"]
        assert "uv_transform" not in layers[0]
        assert layers[1]["uv_transform"] == pytest.approx(pac_layer_uv_transform(
            (("_dyeingTransformProperty0", 13 | (13 << 8)),), "r"))
        assert layers[2]["uv_transform"] == [1, 0, 0, 1, 0, 0]
        assert layers[1]["blend_flags"] == 10
        assert layers[1]["blend_opacity"] == pytest.approx(127 / 255)
        assert layers[1]["tint"][3] == 0  # No authored dye is not a white dye.


def test_ver2_grime_layers_state_the_game_ramp_and_their_detail_mask(tmp_path: Path):
    from cdmw.domain.material_layer_uv import pac_grime_uv_transform

    source, *_ = _write_schema8_preview_core_fixture(tmp_path)
    native = json.loads((source / "manifest.json").read_text())
    detail_mask = tmp_path / "plate_mg.dds"
    detail_mask.write_bytes(b"DDS " + b"M" * 512)
    base = native["batches"][0]["material_layers"][0]
    grime = dict(base, layer_role="grime", component_scope_id="piece-a",
                 mask_parameter="_colorBlendingMaskTexture",
                 mask_source=base["diffuse_source"], mask_archive_path="character/texture/plate_ma.dds")
    native["batches"][0]["material_layers"].extend([
        dict(grime, mask_channel="r", source_parameter="_grimeDiffuseTextureR"),
        dict(grime, mask_channel="g", source_parameter="_grimeDiffuseTextureG"),
        # Blue has no authored ramp parameter: it stays without the rule.
        dict(grime, mask_channel="b", source_parameter="_grimeDiffuseTextureB"),
    ])
    parameters = [
        dict(component_scope_id="piece-a", owner_wrapper_item_id="fixture-wrapper-1",
             material_wrapper_index=0, parameter_name=name, integer_value=value)
        for name, value in (
            ("_grimeBlendingParameterR", 0x8E003333), ("_grimeBlendingParameterG", 0x41001010),
            ("_grimeBlendingParameterB", 0x1B003333), ("_grimeBlendingOpacityParameter", 0xA7E0FF93),
        )
    ]
    parameters.append(dict(
        component_scope_id="piece-a", owner_wrapper_item_id="fixture-wrapper-1",
        material_wrapper_index=0, parameter_name="_tintColorR", value="#b2a4a4ff"))
    parameters.append(dict(
        component_scope_id="piece-a", owner_wrapper_item_id="fixture-wrapper-1",
        material_wrapper_index=0, parameter_name="_detailMaskTexture", value="",
        resolved_source_path=str(detail_mask),
        resolved_archive_path="character/texture/plate_mg.dds"))
    native["material_conservation"].update(parameters=parameters, declared_parameter_count=6,
                                           transported_parameter_count=6)
    (source / "manifest.json").write_text(json.dumps(native))
    package = build_rust_preview_package_from_preview_core(
        source, output_package_dir=tmp_path / "full", material_quality="full")
    graph = json.loads(package.manifest_path.read_text())["preview_core_material_graph"]
    red, green, blue = graph["materials"][0]["layers"][1:]
    assert red["grime_blend"] == [0x93, 0xFF, 0x8E]
    assert green["grime_blend"] == [0xE0, 0xA7, 0x41]
    assert red["uv_transform"] == pytest.approx(pac_grime_uv_transform(0x8E003333))
    assert red["tint"] == pytest.approx([0xB2 / 255, 0xA4 / 255, 0xA4 / 255, 1.0])
    assert green["tint"][3] == 0  # No authored tint leaves the grime texture's own colour.
    for layer in (red, green):
        assert layer["detail_mask_declared"] is True
        assert layer["detail_mask_archive_path"] == "character/texture/plate_mg.dds"
        assert layer["detail_mask"]["byte_length"] == 516
    assert red["detail_mask"]["sha256"] == green["detail_mask"]["sha256"]
    assert "grime_blend" not in blue and "detail_mask" not in blue
    assert all("scratch" not in layer for layer in (red, green, blue))
    # Base colour and the three masks, plus the detail mask on the two drawn layers.
    assert graph["source_edge_count"] == 1 + 2 * 3 + 2
    assert graph["unique_resource_count"] == 2


def _ver2_grime_fixture(tmp_path: Path, *, detail_mask_exists: bool = True):
    source, *_ = _write_schema8_preview_core_fixture(tmp_path)
    native = json.loads((source / "manifest.json").read_text())
    detail_mask = tmp_path / "plate_mg.dds"
    if detail_mask_exists:
        detail_mask.write_bytes(b"DDS " + b"M" * 512)
    base = native["batches"][0]["material_layers"][0]
    native["batches"][0]["material_layers"].append(dict(
        base, layer_role="grime", component_scope_id="piece-a", mask_channel="r",
        source_parameter="_grimeDiffuseTextureR", mask_parameter="_colorBlendingMaskTexture",
        mask_source=base["diffuse_source"], mask_archive_path="character/texture/plate_ma.dds"))
    wrapper = dict(component_scope_id="piece-a", owner_wrapper_item_id="fixture-wrapper-1",
                   material_wrapper_index=0)
    parameters = [
        dict(wrapper, parameter_name="_grimeBlendingParameterR", integer_value=0x8E003333),
        dict(wrapper, parameter_name="_grimeBlendingOpacityParameter", integer_value=0xA7E0FF93),
        dict(wrapper, parameter_name="_detailMaskTexture", value="",
             resolved_source_path=str(detail_mask),
             resolved_archive_path="character/texture/plate_mg.dds"),
    ]
    native["material_conservation"].update(parameters=parameters, declared_parameter_count=3,
                                           transported_parameter_count=3)
    (source / "manifest.json").write_text(json.dumps(native))
    return source, native, detail_mask


def test_ver2_grime_survives_direct_promotion_and_the_package_cache(tmp_path: Path):
    from cdmw.domain.material_layer_uv import detail_mask_sources
    from cdmw.rendering.native_preview_core import _native_preview_core_manifest_dds_paths
    from cdmw.services.mesh_rust_preview_promotion import promote_rust_preview_package_from_preview_core

    source, native, detail_mask = _ver2_grime_fixture(tmp_path)
    assert detail_mask_sources(native) == (str(detail_mask),)
    # The post-job prune of the DDS cache must keep the mask: no layer row names it.
    assert detail_mask in _native_preview_core_manifest_dds_paths(source)
    direct = build_rust_preview_package_from_preview_core(
        source, output_package_dir=tmp_path / "direct", material_quality="direct")
    promoted = promote_rust_preview_package_from_preview_core(
        direct, source, source_manifest=native, output_package_dir=tmp_path / "promoted")
    first = build_or_lookup_rust_preview_package(
        source, cache_root=tmp_path / "cache", archive_identity="ver2-grime")
    cached = build_or_lookup_rust_preview_package(
        source, cache_root=tmp_path / "cache", archive_identity="ver2-grime")
    for package, full in ((direct, False), (promoted, True), (first, True), (cached, True)):
        manifest = json.loads(package.manifest_path.read_text())
        graph = manifest["preview_core_material_graph"]
        grime = graph["materials"][0]["layers"][1]
        assert grime["grime_blend"] == [0x93, 0xFF, 0x8E]
        assert grime["detail_mask_declared"] is True
        assert grime["detail_mask_archive_path"] == "character/texture/plate_mg.dds"
        if full:
            reference = grime["detail_mask"]
            assert (package.manifest_path.parent / reference["path"]).read_bytes() == detail_mask.read_bytes()
        else:
            assert grime["detail_mask"] is None
        # The base colour and the grime layer's colour and mask, plus its detail mask.
        assert graph["source_edge_count"] == 4


def test_a_missing_detail_mask_costs_the_wear_not_the_preview(tmp_path: Path):
    source, _native, detail_mask = _ver2_grime_fixture(tmp_path, detail_mask_exists=False)
    assert not detail_mask.exists()
    package = build_rust_preview_package_from_preview_core(
        source, output_package_dir=tmp_path / "full", material_quality="full")
    grime = json.loads(package.manifest_path.read_text())["preview_core_material_graph"]["materials"][0]["layers"][1]
    assert "grime_blend" not in grime and "detail_mask" not in grime


def test_ver2_colour_layers_state_their_scratch_bytes_tint_and_detail_mask(tmp_path: Path):
    source, *_ = _write_schema8_preview_core_fixture(tmp_path)
    native = json.loads((source / "manifest.json").read_text())
    detail_mask = tmp_path / "plate_mg.dds"
    detail_mask.write_bytes(b"DDS " + b"M" * 512)
    base = native["batches"][0]["material_layers"][0]
    detail = dict(base, layer_role="detail", component_scope_id="piece-a",
                  mask_parameter="_colorBlendingMaskTexture",
                  mask_source=base["diffuse_source"], mask_archive_path="character/texture/plate_ma.dds")
    native["batches"][0]["material_layers"].extend([
        dict(detail, mask_channel="r", source_parameter="_detailDiffuseMaskR"),
        dict(detail, mask_channel="g", source_parameter="_detailDiffuseMaskG"),
        dict(detail, layer_role="detail", mask_channel="b", source_parameter="_detailDiffuseMaskB",
             component_scope_id="piece-b"),
    ])
    wrapper = dict(component_scope_id="piece-a", owner_wrapper_item_id="fixture-wrapper-1",
                   material_wrapper_index=0)
    parameters = [
        dict(wrapper, parameter_name="_scratchRoughness", integer_value=0x597F9B),
        dict(wrapper, parameter_name="_scratchMetallic", integer_value=0x7F7FFF),
        dict(wrapper, parameter_name="_scratchTintColorR", value="#c8b9b42d"),
        dict(wrapper, parameter_name="_detailMaskTexture", value="",
             resolved_source_path=str(detail_mask),
             resolved_archive_path="character/texture/plate_mg.dds"),
    ]
    native["material_conservation"].update(parameters=parameters, declared_parameter_count=4,
                                           transported_parameter_count=4)
    (source / "manifest.json").write_text(json.dumps(native))
    package = build_rust_preview_package_from_preview_core(
        source, output_package_dir=tmp_path / "full", material_quality="full")
    graph = json.loads(package.manifest_path.read_text())["preview_core_material_graph"]
    red, green, other_wrapper = graph["materials"][0]["layers"][1:]
    assert red["scratch"] == [0x9B, 0xFF]
    assert red["scratch_tint"] == pytest.approx([0xC8 / 255, 0xB9 / 255, 0xB4 / 255, 0x2D / 255])
    assert green["scratch"] == [0x7F, 0x7F]
    assert "scratch_tint" not in green
    for layer in (red, green):
        assert layer["detail_mask_archive_path"] == "character/texture/plate_mg.dds"
        assert layer["detail_mask"]["byte_length"] == 516
    # A layer of another wrapper has none of these parameters, so no scratch rule.
    assert "scratch" not in other_wrapper and "detail_mask" not in other_wrapper


def _legacy_dye_fixture(tmp_path: Path, family: str, *, mask_exists: bool = True):
    source, *_ = _write_schema8_preview_core_fixture(tmp_path)
    native = json.loads((source / "manifest.json").read_text())
    mask = tmp_path / "tunic_m.dds"
    if mask_exists:
        mask.write_bytes(b"DDS " + b"M" * 512)
    base = native["batches"][0]["material_layers"][0]
    base.update(shader_family=family, component_scope_id="piece-a")
    wrapper = dict(component_scope_id="piece-a", owner_wrapper_item_id=base["owner_wrapper_item_id"],
                   material_wrapper_index=base["material_wrapper_index"])
    parameters = [
        dict(wrapper, parameter_name="_dyeingColorMaskR", value="#4a4639ff"),
        dict(wrapper, parameter_name="_dyeingColorMaskG", value="#a35835d4"),
        # No alpha: the game shows no blue dye, so no row.
        dict(wrapper, parameter_name="_dyeingColorMaskB", value="#60492000"),
        dict(wrapper, parameter_name="_maskTexture", value="",
             resolved_source_path=str(mask),
             resolved_archive_path="character/texture/tunic_m.dds"),
        # Another wrapper's colours are not this part's.
        dict(wrapper, owner_wrapper_item_id="other", parameter_name="_dyeingColorMaskB", value="#ffffffff"),
    ]
    native["material_conservation"].update(parameters=parameters, declared_parameter_count=5,
                                           transported_parameter_count=5)
    (source / "manifest.json").write_text(json.dumps(native))
    return source, native, mask


@pytest.mark.parametrize(
    ("family", "dyed"),
    (
        ("SkinnedMeshStandard", True), ("SkinnedMeshCloth", True), ("SkinnedMeshFur", True),
        ("SkinnedMeshEmissive", True), ("SkinnedMeshAmplifiedGlare", True),
        ("SkinnedMeshWing", True), ("SkinnedMeshPoster", True),
        # No Ver2 shader reads `_dyeingColorMask*`, and BlendHeight has no dye.
        ("SkinnedMeshStandard_Ver2", False), ("SkinnedMeshCloth_Ver2", False),
        ("SkinnedMeshBlendHeight", False), ("SkinnedMeshHair", False),
    ),
)
def test_legacy_families_state_their_dye_as_rows_on_the_mask_texture(tmp_path: Path, family: str, dyed: bool):
    """`cd_m0001_00_no_phm_ub_43007`: a cream tunic whose wrapper says dark olive drew undyed."""
    from cdmw.domain.material_layer_uv import detail_mask_sources

    source, native, mask = _legacy_dye_fixture(tmp_path, family)
    assert str(mask) in detail_mask_sources(native)  # Kept alive with the layer sources.
    package = build_rust_preview_package_from_preview_core(
        source, output_package_dir=tmp_path / "full", material_quality="full")
    layers = json.loads(package.manifest_path.read_text())["preview_core_material_graph"]["materials"][0]["layers"]
    seeds = [layer for layer in layers if layer["layer_role"] == "color_seed"]
    if not dyed:
        assert not seeds
        return
    assert [(seed["mask_channel"], seed["source_parameter"]) for seed in seeds] == [
        ("r", "_dyeingColorMaskR"), ("g", "_dyeingColorMaskG"),
    ]
    assert seeds[0]["tint"] == pytest.approx([0x4A / 255, 0x46 / 255, 0x39 / 255, 1.0])
    assert seeds[1]["tint"] == pytest.approx([0xA3 / 255, 0x58 / 255, 0x35 / 255, 0xD4 / 255])
    for seed in seeds:
        assert seed["mask_parameter"] == "_maskTexture"
        assert seed["mask_declared"] is True and seed["diffuse_declared"] is False
        assert seed["mask_archive_path"] == "character/texture/tunic_m.dds"
        assert (package.manifest_path.parent / seed["mask"]["path"]).read_bytes() == mask.read_bytes()
        assert seed["owner_wrapper_item_id"] == layers[0]["owner_wrapper_item_id"]
        assert seed["shader_family"] == family


@pytest.mark.parametrize(
    ("family", "declared", "expected"),
    (
        # `cd_phm_00_hand_00_0407` (wolf fur): only `_detailNormalMaskR` and
        # `_detailHeightMaskR`; the paired file is the height map and drew as noise.
        ("SkinnedMeshFur", False, False),
        ("SkinnedMeshStandard", True, None),
        ("SkinnedMeshStandard_Ver2", False, None),
    ),
)
def test_a_legacy_layer_says_when_its_colour_map_is_not_the_wrappers_own(
    tmp_path: Path, family: str, declared: bool, expected,
):
    source, *_ = _write_schema8_preview_core_fixture(tmp_path)
    native = json.loads((source / "manifest.json").read_text())
    base = native["batches"][0]["material_layers"][0]
    base.update(shader_family=family, component_scope_id="piece-a")
    native["batches"][0]["material_layers"].append(dict(
        base, layer_role="detail", mask_channel="r", source_parameter="_detailDiffuseMaskR",
        mask_parameter="_maskTexture", mask_source=base["diffuse_source"],
        mask_archive_path="character/texture/wolf_m.dds"))
    wrapper = dict(component_scope_id="piece-a", owner_wrapper_item_id=base["owner_wrapper_item_id"],
                   material_wrapper_index=base["material_wrapper_index"])
    parameters = [dict(wrapper, parameter_name="_dyeingGlobalOpacity", integer_value=0x00FF00FF)]
    if declared:
        parameters.append(dict(wrapper, parameter_name="_detailDiffuseMaskR", value="",
                               resolved_source_path=base["diffuse_source"],
                               resolved_archive_path="character/texture/weave.dds"))
    native["material_conservation"].update(parameters=parameters, declared_parameter_count=len(parameters),
                                           transported_parameter_count=len(parameters))
    (source / "manifest.json").write_text(json.dumps(native))
    package = build_rust_preview_package_from_preview_core(
        source, output_package_dir=tmp_path / "full", material_quality="full")
    detail = json.loads(package.manifest_path.read_text())["preview_core_material_graph"]["materials"][0]["layers"][1]
    assert detail["layer_role"] == "detail" and detail["blend_opacity"] == 1.0
    assert detail.get("colour_authored") is expected


def test_a_missing_mask_texture_costs_the_dye_not_the_preview(tmp_path: Path):
    source, _native, mask = _legacy_dye_fixture(tmp_path, "SkinnedMeshStandard", mask_exists=False)
    assert not mask.exists()
    package = build_rust_preview_package_from_preview_core(
        source, output_package_dir=tmp_path / "full", material_quality="full")
    layers = json.loads(package.manifest_path.read_text())["preview_core_material_graph"]["materials"][0]["layers"]
    assert [layer["layer_role"] for layer in layers] == ["base"]


def _ver2_overlay_fixture(tmp_path: Path, family: str, *, declared: bool = True, exists: bool = True,
                          luma=()):
    source, *_ = _write_schema8_preview_core_fixture(tmp_path)
    native = json.loads((source / "manifest.json").read_text())
    overlay = tmp_path / "plate_o.dds"
    if exists:
        overlay.write_bytes(b"DDS " + b"O" * 512)
    base = native["batches"][0]["material_layers"][0]
    native["batches"][0]["material_layers"].append(dict(
        base, layer_role="detail", mask_channel="r", component_scope_id="piece-a", shader_family=family,
        source_parameter="_detailDiffuseMaskR", mask_parameter="_colorBlendingMaskTexture",
        mask_source=base["diffuse_source"], mask_archive_path="character/texture/plate_ma.dds"))
    wrapper = dict(component_scope_id="piece-a", owner_wrapper_item_id=base["owner_wrapper_item_id"],
                   material_wrapper_index=base["material_wrapper_index"])
    parameters = [dict(wrapper, parameter_name="_dyeingGlobalOpacity", integer_value=0x00FFFFFF)]
    if declared:
        parameters.append(dict(wrapper, parameter_name="_overlayColorTexture", value="",
                               resolved_source_path=str(overlay),
                               resolved_archive_path="character/texture/plate_o.dds"))
    for channel in luma:
        parameters.append(dict(wrapper, parameter_name=f"_dyeingCustomPropertyMask{channel}",
                               integer_value=0x10000 | 0x21))
    native["material_conservation"].update(parameters=parameters, declared_parameter_count=len(parameters),
                                           transported_parameter_count=len(parameters))
    (source / "manifest.json").write_text(json.dumps(native))
    package = build_rust_preview_package_from_preview_core(
        source, output_package_dir=tmp_path / "full", material_quality="full")
    layers = json.loads(package.manifest_path.read_text())["preview_core_material_graph"]["materials"][0]["layers"]
    return package, overlay, [layer for layer in layers if layer["layer_role"] == "overlay"]


def test_a_ver2_wrapper_states_its_overlay_colour_map_as_one_row(tmp_path: Path):
    """The game applies `_overlayColorTexture` to every Ver2 pixel; CDMW dropped it."""
    package, overlay, rows = _ver2_overlay_fixture(tmp_path, "SkinnedMeshCloth_Ver2", luma="GB")
    (row,) = rows
    assert row["source_parameter"] == "_overlayColorTexture" and row["mask_parameter"] == ""
    assert row["diffuse_declared"] is True and row["mask_declared"] is False
    assert row["diffuse_archive_path"] == "character/texture/plate_o.dds"
    assert (package.manifest_path.parent / row["diffuse"]["path"]).read_bytes() == overlay.read_bytes()
    assert row["blend_flags"] == 0b110  # Layers G and B overlay the map's luma.


def test_a_ver2_wrapper_without_an_overlay_map_gets_no_overlay_step(tmp_path: Path):
    """The engine's default there is neutral grey (0x80 pixels): the game's step changes nothing."""
    _package, _overlay, rows = _ver2_overlay_fixture(tmp_path, "SkinnedMeshStandard_Ver2", declared=False)
    assert rows == []


def test_a_missing_overlay_map_leaves_the_overlay_step_out(tmp_path: Path):
    _package, overlay, rows = _ver2_overlay_fixture(tmp_path, "SkinnedMeshStandard_Ver2", exists=False)
    assert not overlay.exists() and rows == []


@pytest.mark.parametrize("family", ("SkinnedMeshStandard", "SkinnedMeshCloth", "SkinnedMeshHair"))
def test_only_ver2_families_run_the_overlay_step(tmp_path: Path, family: str):
    _package, _overlay, rows = _ver2_overlay_fixture(tmp_path, family)
    assert rows == []


def _ver2_blend_fixture(tmp_path: Path, *, family="SkinnedMeshCloth_Ver2", opacity=0xFFFFFFFF, exists=True,
                        extra=()):
    source, *_ = _write_schema8_preview_core_fixture(tmp_path)
    native = json.loads((source / "manifest.json").read_text())
    symbol = tmp_path / "symbol_dec.dds"
    if exists:
        symbol.write_bytes(b"DDS " + b"S" * 512)
    base = native["batches"][0]["material_layers"][0]
    native["batches"][0]["material_layers"].append(dict(
        base, layer_role="detail", mask_channel="r", component_scope_id="piece-a", shader_family=family,
        source_parameter="_detailDiffuseMaskR", mask_parameter="_colorBlendingMaskTexture",
        mask_source=base["diffuse_source"], mask_archive_path="character/texture/sail_ma.dds"))
    wrapper = dict(component_scope_id="piece-a", owner_wrapper_item_id=base["owner_wrapper_item_id"],
                   material_wrapper_index=base["material_wrapper_index"])
    parameters = [
        dict(wrapper, parameter_name="_dyeingGlobalOpacity", integer_value=opacity),
        dict(wrapper, parameter_name="_detailDiffuseBlend", value="",
             resolved_source_path=str(symbol), resolved_archive_path="character/texture/symbol_dec.dds"),
        *(dict(wrapper, **row) for row in extra),
    ]
    native["material_conservation"].update(parameters=parameters, declared_parameter_count=len(parameters),
                                           transported_parameter_count=len(parameters))
    (source / "manifest.json").write_text(json.dumps(native))
    package = build_rust_preview_package_from_preview_core(
        source, output_package_dir=tmp_path / "full", material_quality="full")
    layers = json.loads(package.manifest_path.read_text())["preview_core_material_graph"]["materials"][0]["layers"]
    return package, symbol, [layer for layer in layers if layer["source_parameter"] == "_detailDiffuseBlend"]


def test_a_ver2_wrapper_states_its_blend_layer_as_one_placed_row(tmp_path: Path):
    """The griffin on the great helm `cd_phm_00_hel_set_0101`: `_detailDiffuseBlend` was dropped.

    The parameter values here are those of a sail wrapper of `cd_r0048_00_bigship_sail_0001`.
    """
    from cdmw.domain.material_layer_uv import pac_blend_layer_uv_transform

    extra = (
        dict(parameter_name="_dyeingDetailLayerColorBlend", value="#4d1a1aff"),
        dict(parameter_name="_dyeingTransformProperty4", integer_value=0x7FA9FFFF),
        dict(parameter_name="_dyeingPropertyBlend", integer_value=0x80B97F00),
        dict(parameter_name="_dyeingBlendTextureTranslation", integer_value=3075252249),
    )
    package, symbol, rows = _ver2_blend_fixture(tmp_path, opacity=0x80FFFFFF, extra=extra)
    (row,) = rows
    assert row["layer_role"] == "overlay" and row["mask_parameter"] == ""
    assert row["diffuse_archive_path"] == "character/texture/symbol_dec.dds"
    assert (package.manifest_path.parent / row["diffuse"]["path"]).read_bytes() == symbol.read_bytes()
    assert row["tint"] == pytest.approx([0x4D / 255, 0x1A / 255, 0x1A / 255, 1.0])
    assert row["blend_opacity"] == pytest.approx(0x80 / 255)
    assert row["uv_transform"] == pytest.approx(pac_blend_layer_uv_transform((
        ("_dyeingTransformProperty4", 0x7FA9FFFF), ("_dyeingPropertyBlend", 0x80B97F00),
        ("_dyeingBlendTextureTranslation", 3075252249),
    )))


def test_a_blend_layer_without_a_dye_keeps_its_own_colour(tmp_path: Path):
    _package, _symbol, rows = _ver2_blend_fixture(tmp_path)
    (row,) = rows
    assert row["tint"][3] == 0 and row["blend_opacity"] == 1.0
    # The engine's defaults: scale 1, no turn, no translation.
    assert row["uv_transform"] == pytest.approx([1.0, 0.0, 0.0, 1.0, 0.0, 0.0], abs=1e-6)


def test_the_blend_layer_carries_the_symbols_normal_and_material(tmp_path: Path):
    """The round shield cd_phm_03_shield_0100: the game draws the symbol's
    `_detailNormalBlend` (replacing the surface's normal, option bit 6) and moves
    roughness and metal to `_detailMaterialBlend` (flag bits 13 and 14). CDMW drew
    the symbol's colour only."""
    normal = tmp_path / "symbol_dec_n.dds"
    normal.write_bytes(b"DDS " + b"N" * 512)
    material = tmp_path / "symbol_dec_sp.dds"
    material.write_bytes(b"DDS " + b"M" * 512)
    extra = (
        dict(parameter_name="_colorBlendingFlag", integer_value=32767),
        dict(parameter_name="_colorBlendingOptionBitFlag", integer_value=64),
        dict(parameter_name="_dyeingTransformProperty4", integer_value=0x838CA999),
        dict(parameter_name="_dyeingPropertyBlend", integer_value=2709464447),
        dict(parameter_name="_detailNormalBlend", value="", resolved_source_path=str(normal),
             resolved_archive_path="character/texture/symbol_dec_n.dds"),
        dict(parameter_name="_detailMaterialBlend", value="", resolved_source_path=str(material),
             resolved_archive_path="character/texture/symbol_dec_sp.dds"),
    )
    package, _symbol, rows = _ver2_blend_fixture(tmp_path, opacity=0xAFFFFFFF, extra=extra)
    (row,) = rows
    assert row["blend_flags"] == 15
    assert row["blend_surface"] == pytest.approx([140 * 2 / 255 - 1, 131 * 2 / 255 - 1, 161 / 255 * 2 * math.pi - math.pi], abs=1e-5)
    assert row["normal_archive_path"] == "character/texture/symbol_dec_n.dds"
    assert row["material_archive_path"] == "character/texture/symbol_dec_sp.dds"
    root = package.manifest_path.parent
    assert (root / row["normal"]["path"]).read_bytes() == normal.read_bytes()
    assert (root / row["material"]["path"]).read_bytes() == material.read_bytes()


def test_a_symbol_without_its_normal_and_material_files_keeps_its_colour(tmp_path: Path):
    extra = (dict(parameter_name="_colorBlendingFlag", integer_value=32767),)
    _package, _symbol, rows = _ver2_blend_fixture(tmp_path, extra=extra)
    (row,) = rows
    assert row["blend_flags"] == 7 and row["normal"] is None and row["material"] is None


@pytest.mark.parametrize(
    "arguments",
    (
        dict(opacity=0x00FFFFFF),  # Byte 3 zero: the game skips the layer.
        dict(exists=False),  # No file: nothing to draw.
        dict(family="SkinnedMeshStandard"),  # The legacy rule has no blend layer.
    ),
)
def test_the_blend_layer_is_left_out_when_the_game_would_not_draw_it(tmp_path: Path, arguments):
    _package, _symbol, rows = _ver2_blend_fixture(tmp_path, **arguments)
    assert rows == []


def _eye_fixture(tmp_path: Path, parameters):
    source, *_ = _write_schema8_preview_core_fixture(tmp_path)
    native = json.loads((source / "manifest.json").read_text())
    base = native["batches"][0]["material_layers"][0]
    base["shader_family"] = "SkinnedMeshEye"
    iris = tmp_path / "eye_iris.dds"
    iris.write_bytes(b"DDS " + b"I" * 512)
    native["batches"][0]["material_layers"].append(dict(
        base, layer_role="overlay", mask_channel="a", source_parameter="_irisDiffuseTexture",
        mask_parameter="_irisDiffuseTexture", diffuse_source=str(iris),
        diffuse_archive_path="character/texture/eye_iris.dds", mask_source=str(iris),
        mask_archive_path="character/texture/eye_iris.dds"))
    wrapper = dict(owner_wrapper_item_id=base["owner_wrapper_item_id"],
                   material_wrapper_index=base["material_wrapper_index"])
    rows = []
    for name, value in parameters.items():
        if name.endswith("Texture"):
            path = tmp_path / f"{name}.dds"
            path.write_bytes(b"DDS " + name.encode() * 40)
            rows.append(dict(wrapper, parameter_name=name, value="", resolved_source_path=str(path),
                             resolved_archive_path=f"character/texture/{name}.dds"))
        else:
            rows.append(dict(wrapper, parameter_name=name, value=str(value),
                             integer_value=value if isinstance(value, int) else None))
    native["material_conservation"].update(parameters=rows, declared_parameter_count=len(rows),
                                           transported_parameter_count=len(rows))
    (source / "manifest.json").write_text(json.dumps(native))
    package = build_rust_preview_package_from_preview_core(
        source, output_package_dir=tmp_path / "full", material_quality="full")
    return json.loads(package.manifest_path.read_text())["preview_core_material_graph"]["materials"][0]["layers"]


def test_an_eye_states_its_iris_surface_maps_and_eye_words(tmp_path: Path):
    """SkinnedMeshEye lerps normal and roughness toward the iris maps; CDMW dropped them."""
    base, iris = _eye_fixture(tmp_path, {
        "_eyeProperty0": 0xB6FF2600, "_eyeProperty1": 0xFF01FF61, "_eyeProperty2": "",
        "_irisBrightness": "0.400000",
        "_irisNormalTexture": None, "_irisMaterialTexture": None,
    })
    assert base["eye_properties"] == [0xB6FF2600, 0xFF01FF61, 0x0000FF00]
    assert base["iris_brightness"] == pytest.approx(0.4)
    assert iris["normal_archive_path"] == "character/texture/_irisNormalTexture.dds"
    assert iris["material_archive_path"] == "character/texture/_irisMaterialTexture.dds"
    assert iris["normal"] is not None and iris["material"] is not None


def test_an_eye_without_its_properties_takes_the_games_defaults(tmp_path: Path):
    base, iris = _eye_fixture(tmp_path, {})
    # IrisSize 0.5, UseMaterialTextureRoughness 0, EyeImageScale 1, DynamicEyeColor 1.
    assert base["eye_properties"] == [0x80401A00, 0xFF00FFFF, 0x0000FF00]
    assert base["iris_brightness"] == pytest.approx(0.5)
    assert iris["normal"] is None and iris["material"] is None


def _called_names(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    result: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name):
            result.add(node.func.id)
        elif isinstance(node.func, ast.Attribute):
            result.add(node.func.attr)
    return result


def test_all_eight_production_consumers_construct_only_the_rust_host() -> None:
    assert RustPreviewHostFrame.__name__ == "RustPreviewHostFrame"
    assert RustPreviewSessionController.__name__ == "RustPreviewSessionController"
    for relative in PRODUCTION_HOST_OWNERS:
        path = ROOT / relative
        calls = _called_names(path)
        assert "RustPreviewHostFrame" in calls, relative
        assert "DotNetPreviewHostFrame" not in calls, relative


def test_rust_preview_package_is_bounded_read_only_and_self_identifying(
    tmp_path: Path,
) -> None:
    package = build_rust_preview_package(
        _triangle(),
        output_package_dir=tmp_path / "package",
        include_material_resources=False,
    )
    assert validate_rust_preview_package(package.package_dir) == ()
    resolved = rust_preview_package_from_path(package.package_dir)
    assert resolved.package_dir == package.package_dir.resolve()
    manifest = json.loads(package.manifest_path.read_text(encoding="utf-8"))
    assert manifest["schema"] == RUST_PREVIEW_PACKAGE
    assert manifest["protocol"] == RUST_PREVIEW_PROTOCOL
    assert manifest["renderer"] == RUST_MESH_RENDERER
    assert manifest["edit_backend"] == RUST_PREVIEW_BACKEND
    assert manifest["interaction_profile"] == "read_only"
    assert manifest["output_policy"] == {
        "archive_writes": False,
        "policy": "read_only_preview",
    }
    assert not package.edit_operations_path.exists()


@pytest.mark.parametrize(
    "bounds, axis, view_direction, screen_up_direction",
    [
        (((-0.1, -2.0, -0.2), (0.1, 2.0, 0.2)), "x", [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]),
        (((-0.1, -0.01, -2.0), (0.1, 0.01, 2.0)), "y", [0.0, -1.0, 0.0], [1.0, 0.0, 0.0]),
        (((-2.0, -0.01, -0.1), (2.0, 0.01, 0.1)), "y", [0.0, -1.0, 0.0], [0.0, 0.0, 1.0]),
        (((-0.1, -2.0, -0.2), (0.1, 2.0, 0.2)), "z", [0.0, 0.0, 1.0], [0.0, 1.0, 0.0]),
    ],
)
def test_preview_package_carries_semantic_broadside_camera_and_fit_bounds(
    tmp_path: Path, bounds: tuple, axis: str, view_direction: list[float], screen_up_direction: list[float],
) -> None:
    initial_view = semantic_initial_view(bounds, axis)

    package = build_rust_preview_package(
        _triangle(),
        output_package_dir=tmp_path / "semantic-view",
        include_material_resources=False,
        framing_bounds=bounds,
        initial_view=initial_view,
    )

    manifest = json.loads(package.manifest_path.read_text(encoding="utf-8"))
    assert manifest["state"]["preview_scene"]["framing"]["initial_view"] == {
        "view_direction": view_direction,
        "screen_up_direction": screen_up_direction,
        "fit_bounds": [list(bounds[0]), list(bounds[1])],
    }


@pytest.mark.parametrize("damage", ["delete", "changed", "escape", "missing_reference", "writable", "texture_reference"])
def test_cached_preview_rejects_incomplete_or_changed_owned_resources(tmp_path: Path, damage: str) -> None:
    package = build_rust_preview_package(_triangle(), output_package_dir=tmp_path / "package", include_material_resources=False)
    manifest = json.loads(package.manifest_path.read_text(encoding="utf-8"))
    resource = package.package_dir / manifest["document"]["path"]
    if damage == "delete":
        resource.unlink()
    elif damage == "changed":
        data = bytearray(resource.read_bytes())
        data[-2] ^= 1
        resource.write_bytes(data)
    elif damage == "escape":
        outside = tmp_path / "outside.json"
        outside.write_bytes(resource.read_bytes())
        manifest["document"]["path"] = "../outside.json"
    elif damage == "missing_reference":
        del manifest["channels"]["sha256"]
    elif damage == "writable":
        manifest["output_policy"]["archive_writes"] = True
    else:
        manifest["textures"] = [{"file": {}}]
    package.manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert validate_rust_preview_package(package.package_dir)


@pytest.mark.parametrize("cancel", [False, True])
def test_failed_preview_publication_removes_only_its_staging_directory(tmp_path: Path, monkeypatch, cancel: bool) -> None:
    import cdmw.services.mesh_rust_preview_package as owner
    from cdmw.domain.cancellation import RunCancelled

    unrelated = tmp_path / "keep.txt"
    unrelated.write_text("keep", encoding="utf-8")
    destination = tmp_path / "package"

    def fail_after_geometry(*args, **kwargs):
        assert not destination.exists()
        assert list(tmp_path.glob(".rust-preview-*/package/*.json"))
        raise RunCancelled("cancelled") if cancel else ValueError("injected failure")

    from cdmw.services import mesh_rust_authoring
    monkeypatch.setattr(mesh_rust_authoring, "_mesh_channel_payload", fail_after_geometry)
    with pytest.raises(RunCancelled if cancel else ValueError):
        build_rust_preview_package(_triangle(), output_package_dir=destination, include_material_resources=False)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["keep.txt"]
    assert unrelated.read_text(encoding="utf-8") == "keep"


def test_preview_publication_preserves_an_existing_package(tmp_path: Path) -> None:
    destination = tmp_path / "package"
    destination.mkdir()
    marker = destination / "resident.txt"
    marker.write_text("resident", encoding="utf-8")
    with pytest.raises(FileExistsError):
        build_rust_preview_package(_triangle(), output_package_dir=destination, include_material_resources=False)
    assert marker.read_text(encoding="utf-8") == "resident"


def _strict_json(path: Path):
    def refuse(name: str):
        raise ValueError(f"{path.name} holds {name}, which the Rust host cannot read")
    return json.loads(path.read_text(encoding="utf-8"), parse_constant=refuse)


def test_preview_document_draws_unauthored_uvs_at_zero_and_refuses_broken_geometry(tmp_path: Path) -> None:
    # Shipped static meshes without texture coordinates store NaN in their UV field.
    mesh = _triangle()
    mesh.submeshes[0].uvs[1] = (float("nan"), float("nan"))
    package = build_rust_preview_package(mesh, output_package_dir=tmp_path / "package", include_material_resources=False)
    document = _strict_json(package.package_dir / "document.json")
    assert document["lods"][0]["submeshes"][0]["uvs"] == [[0.0, 1.0], [0.0, 0.0], [0.5, 0.0]]
    assert document["warnings"] == ["LOD 0 part 'triangle': 1 source UVs are not finite numbers and are drawn at 0."]
    assert all(value != value for value in mesh.submeshes[0].uvs[1])

    for channel in ("vertices", "normals"):
        broken = _triangle()
        getattr(broken.submeshes[0], channel)[2] = (0.0, float("inf"), 0.0)
        name = "position" if channel == "vertices" else "normal"
        with pytest.raises(ValueError, match=f"LOD 0 part 'triangle' has a vertex {name} that is not a finite number"):
            build_rust_preview_package(broken, output_package_dir=tmp_path / channel, include_material_resources=False)
        assert not (tmp_path / channel).exists()


def test_gizmo_preferences_reach_the_resident_preview_payload() -> None:
    from cdmw.models import ModelPreviewRenderSettings
    from cdmw.ui.preview.dotnet_host_render_tuning import render_tuning_payloads

    settings = ModelPreviewRenderSettings()
    settings.gizmo_size_scale = 2.0
    settings.gizmo_handle_size_pixels = 16.0
    settings.gizmo_label_size_pixels = 18.0
    settings.gizmo_line_thickness_pixels = 3.0
    settings.gizmo_x_axis_color = "#AABBCC"
    settings.gizmo_label_color = "#DDEEFF"
    quality, _ = render_tuning_payloads(settings, {})
    for key in ("gizmo_size_scale", "gizmo_handle_size_pixels", "gizmo_label_size_pixels",
                "gizmo_line_thickness_pixels", "gizmo_x_axis_color", "gizmo_y_axis_color",
                "gizmo_z_axis_color", "gizmo_label_color", "gizmo_highlight_color"):
        assert quality[key] == getattr(settings, key)


def test_effect_sprite_resources_are_hash_deduplicated_and_path_bounded(
    tmp_path: Path,
) -> None:
    texture = b"DDS " + bytes(range(124))
    digest = hashlib.sha256(texture).hexdigest()
    resources = {
        "effect/texture/fire_a.dds": texture,
        "effect/texture/fire_alias.dds": texture,
    }
    package = build_rust_preview_package(
        _triangle(),
        output_package_dir=tmp_path / "effect-package",
        include_material_resources=False,
        effects_overlay={"schema": 1, "emitters": []},
        effect_texture_resources=resources,
    )

    manifest = json.loads(package.manifest_path.read_text(encoding="utf-8"))
    references = manifest["effect_textures"]
    assert len(references) == 2
    assert {entry["archive_path"] for entry in references} == set(resources)
    assert {entry["file"]["path"] for entry in references} == {
        f"effect_textures/{digest}.dds"
    }
    assert manifest["state"]["preview_scene"]["effects_overlay"]["texture_files"] == {
        archive_path: f"effect_textures/{digest}.dds" for archive_path in resources
    }
    assert len(list((package.package_dir / "effect_textures").glob("*.dds"))) == 1
    assert validate_rust_preview_package(package.package_dir) == ()

    with pytest.raises(ValueError, match="archive path is invalid"):
        build_rust_preview_package(
            _triangle(),
            output_package_dir=tmp_path / "escaped-effect-package",
            include_material_resources=False,
            effects_overlay={"schema": 1, "emitters": []},
            effect_texture_resources={"../outside.dds": texture},
        )


def test_static_replacement_is_the_only_mesh_input_profile(tmp_path: Path) -> None:
    package = build_rust_preview_package(
        _triangle(),
        output_package_dir=tmp_path / "static",
        include_material_resources=False,
        interaction_profile="static_replacement",
    )
    manifest = json.loads(package.manifest_path.read_text(encoding="utf-8"))
    assert manifest["interaction_profile"] == "static_replacement"
    assert manifest["output_policy"]["archive_writes"] is False


def test_rust_cache_namespace_cannot_alias_the_retired_preview_cache(
    tmp_path: Path, monkeypatch,
) -> None:
    from cdmw.services import mesh_rust_preview_cache as cache
    root = rust_preview_package_cache_root(tmp_path)
    assert RUST_PREVIEW_CACHE_SCHEMA == 20
    upgraded = cache.rust_preview_package_cache_key("same-archive-identity")
    monkeypatch.setattr(cache, "RUST_PREVIEW_CACHE_SCHEMA", 8)
    assert cache.rust_preview_package_cache_key("same-archive-identity") != upgraded
    assert root == tmp_path / "rust_wgpu_v1"
    assert "dotnet" not in root.name.casefold()
    assert "vortice" not in root.name.casefold()


@pytest.mark.parametrize("quality", ["direct", "full"])
@pytest.mark.parametrize("ambiguous_owner", [False, True])
def test_preview_core_skin_detail_keeps_exact_material_owner_factors(
    tmp_path: Path, quality: str, ambiguous_owner: bool,
) -> None:
    source, *_ = _write_schema8_preview_core_fixture(tmp_path)
    source_manifest = source / "manifest.json"
    native = json.loads(source_manifest.read_text(encoding="utf-8"))
    batch = native["batches"][0]
    batch["material_category"] = "skin"
    batch["shader_family"] = "SkinnedMeshSkin"
    skin_layer = {
        "owner_wrapper_item_id": "fixture-wrapper-1",
        "material_wrapper_index": 0,
        "layer_role": "skin_detail",
        "source_parameter": "_skinDetailMaskTexture",
        "mask_parameter": "_skinDetailMaskTexture",
        "mask_channel": "r",
        "detail_scale": 0.015,
        "weight": 0.74,
    }
    inputs = []
    for index, (role, parameter) in enumerate((
        ("mask", "_skinDetailMaskTexture"),
        ("normal", "_skinDetailNormalTexture"),
        ("material", "_skinDetailMaterialTexture"),
    )):
        path = tmp_path / f"skin_{role}.dds"
        path.write_bytes(b"DDS " + bytes([index + 1]) * 1024)
        skin_layer[f"{role}_source"] = str(path)
        skin_layer[f"{role}_archive_path"] = f"character/texture/{path.name}"
        inputs.append({
            "parameter_name": parameter,
            "source_dds_path": str(path),
            "layer_role": "detail",
            "layer_channel": "r",
            "binding_authority": "authoritative",
            # PAC owner identity is deliberately different from source index 4.
            "owner_slot_index": 8 if ambiguous_owner and index == 2 else 7,
        })
    batch["dds_textures"]["material_inputs"] = inputs
    batch["material_layers"].append(skin_layer)
    source_manifest.write_text(json.dumps(native), encoding="utf-8")

    package = build_rust_preview_package_from_preview_core(
        source, output_package_dir=tmp_path / "rust", material_quality=quality,
    )
    manifest = json.loads(package.manifest_path.read_text(encoding="utf-8"))
    presentation = manifest["material_presentations"][0]
    if ambiguous_owner:
        assert presentation["skin_detail_scale"] is None
        assert presentation["skin_detail_opacity"] is None
    else:
        assert presentation["skin_detail_scale"] == pytest.approx(0.015)
        assert presentation["skin_detail_opacity"] == pytest.approx(0.74)
        assert {"skin_detail_mask", "skin_detail_normal", "skin_detail_material"} <= {
            resource["role"] for resource in manifest["textures"]
        }


def test_schema8_preview_core_geometry_bypasses_python_and_large_json_roundtrip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, geometry_bytes, identity_bytes, texture_bytes = (
        _write_schema8_preview_core_fixture(tmp_path)
    )

    def reject_python_decode(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("schema-8 preview must not decode geometry in Python")

    monkeypatch.setattr(
        "cdmw.services.mesh_rust_preview_cache.decode_dotnet_native_preview_package",
        reject_python_decode,
    )
    package = build_or_lookup_rust_preview_package(
        source,
        cache_root=tmp_path / "cache",
        archive_identity="helmet-entry",
        cache_mode="balanced",
        max_bytes=64 * 1024 * 1024,
        target_bytes=48 * 1024 * 1024,
    )
    warm = build_or_lookup_rust_preview_package(
        source,
        cache_root=tmp_path / "cache",
        archive_identity="helmet-entry",
        cache_mode="balanced",
        max_bytes=64 * 1024 * 1024,
        target_bytes=48 * 1024 * 1024,
    )

    manifest = json.loads(package.manifest_path.read_text(encoding="utf-8"))
    assert warm.package_dir == package.package_dir
    direct = manifest["preview_core_geometry"]
    assert direct["schema_version"] == 8
    assert direct["material_graph_version"] == 5
    assert direct["material_semantics_version"] == 10
    assert manifest["material_contract"]["graph_version"] == 5
    assert manifest["material_contract"]["semantics_version"] == 10
    assert manifest["material_contract"]["conservation"]["conserved"] is True
    graph = manifest["preview_core_material_graph"]
    assert graph["schema_version"] == 1
    assert graph["quality"] == "full"
    assert graph["resources_included"] is True
    assert graph["source_edge_count"] == 1
    assert graph["unique_resource_count"] == 1
    assert graph["copied_resource_count"] == 0
    assert graph["materials"][0]["layers"][0]["owner_wrapper_item_id"] == (
        "fixture-wrapper-1"
    )
    assert graph["materials"][0]["layers"][0]["diffuse"] == manifest["textures"][
        0
    ]["file"]
    assert direct["normalization_center"] == [10.0, 20.0, 30.0]
    assert direct["normalization_scale"] == 2.0
    assert len(direct["batches"]) == 1
    batch = direct["batches"][0]
    assert batch["vertex_count"] == 3
    assert batch["vertices"]["sha256"] == hashlib.sha256(
        geometry_bytes
    ).hexdigest().upper()
    assert batch["identity"]["sha256"] == hashlib.sha256(
        identity_bytes
    ).hexdigest().upper()
    assert (
        package.package_dir / batch["vertices"]["path"]
    ).read_bytes() == geometry_bytes
    assert (
        package.package_dir / batch["identity"]["path"]
    ).read_bytes() == identity_bytes
    assert len(manifest["textures"]) == 1
    texture_reference = manifest["textures"][0]["file"]
    assert texture_reference["sha256"] == hashlib.sha256(texture_bytes).hexdigest().upper()
    assert (
        package.package_dir / texture_reference["path"]
    ).read_bytes() == texture_bytes
    assert (package.package_dir / "document.json").stat().st_size < 256
    assert (package.package_dir / "channels.json").stat().st_size < 256
    scene = manifest["state"]["preview_scene"]
    assert scene["protocol_version"] == 2
    assert scene["roles"]["editable"]["submesh_indices"] == [0]
    assert scene["skeleton_overlay"] == {
        "schema_version": 1,
        "enabled": True,
        "bones": [],
    }
    assert scene["part_identities"][0][
        "source_submesh_index"
    ] == 4


def test_native_source_identity_finds_the_published_full_package_before_decoding(tmp_path: Path) -> None:
    from cdmw.services.mesh_rust_preview_cache import lookup_rust_preview_package_from_preview_core_identity

    source, *_ = _write_schema8_preview_core_fixture(tmp_path)
    package = build_or_lookup_rust_preview_package(
        source,
        cache_root=tmp_path / "cache",
        archive_identity="revision-with-archive-and-render-inputs",
        cache_mode="balanced",
        max_bytes=64 * 1024 * 1024,
        target_bytes=48 * 1024 * 1024,
    )
    lookup = dict(cache_root=tmp_path / "cache", archive_identity="revision-with-archive-and-render-inputs")
    assert lookup_rust_preview_package_from_preview_core_identity(**lookup).package_dir == package.package_dir
    assert lookup_rust_preview_package_from_preview_core_identity(
        **{**lookup, "archive_identity": "another-revision"}
    ) is None
    package.manifest_path.unlink()
    assert lookup_rust_preview_package_from_preview_core_identity(**lookup) is None


@pytest.mark.parametrize("after_first_copy", ("unchanged", "changed", "cancelled"))
def test_repeated_material_sources_are_copied_once_without_reusing_changed_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, after_first_copy: str,
) -> None:
    import threading
    from cdmw.domain.cancellation import RunCancelled
    from cdmw.services import mesh_rust_preview_package as owner

    source, *_ = _write_schema8_preview_core_fixture(tmp_path)
    manifest_path = source / "manifest.json"
    native = json.loads(manifest_path.read_text(encoding="utf-8"))
    batch = native["batches"][0]
    batch["material_layers"] = [dict(batch["material_layers"][0]) for _ in range(32)]
    manifest_path.write_text(json.dumps(native), encoding="utf-8")
    stop = threading.Event()
    copy_calls = []
    original = owner._copy_preview_core_material_resource

    def record_copy(*args, **kwargs):
        result = original(*args, **kwargs)
        copy_calls.append(args[1])
        if len(copy_calls) == 1:
            if after_first_copy == "changed":
                args[1].write_bytes(b"DDS " + b"changed" * 200)
            elif after_first_copy == "cancelled":
                stop.set()
        return result

    monkeypatch.setattr(owner, "_copy_preview_core_material_resource", record_copy)
    target = tmp_path / "published"
    if after_first_copy != "unchanged":
        error = RunCancelled if after_first_copy == "cancelled" else ValueError
        with pytest.raises(error, match="[Cc]ancel|changed"):
            build_rust_preview_package_from_preview_core(
                source, output_package_dir=target, cancelled=stop.is_set,
            )
        assert not target.exists()
        return

    package = build_rust_preview_package_from_preview_core(source, output_package_dir=target)
    assert len(copy_calls) == 1, "the same source was read, copied and flushed for every layer"
    assert validate_rust_preview_package(package.package_dir) == ()
    payload = json.loads(package.manifest_path.read_text(encoding="utf-8"))
    graph = payload["preview_core_material_graph"]
    assert graph["source_edge_count"] == 32
    assert graph["unique_resource_count"] == 1
    assert all(layer["diffuse"] == payload["textures"][0]["file"] for layer in graph["materials"][0]["layers"])


@pytest.mark.parametrize("layers, prepared", [
    ([], True),
    ([{"diffuse_archive_path": "game/base.dds", "diffuse_source": "ready.dds"}], True),
    ([{"diffuse_archive_path": "game/base.dds", "diffuse_source": ""}], False),
    ([{"diffuse_source": "missing.dds"}], False),
    (None, False),
])
def test_full_only_tier_requires_every_declared_source(tmp_path, layers, prepared):
    from types import SimpleNamespace
    from cdmw.services.mesh_rust_preview_cache import _PreviewCorePackageRequest

    (tmp_path / "ready.dds").write_bytes(b"prepared immutable source")
    request = SimpleNamespace(source_package=tmp_path, cancelled=None,
        source_manifest={"batches": [{"material_layers": layers}]})
    assert _PreviewCorePackageRequest.all_layer_sources_prepared(request) is prepared


def test_prepared_schema8_preview_core_publishes_full_without_a_redundant_tier(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, _geometry_bytes, _identity_bytes, _texture_bytes = (
        _write_schema8_preview_core_fixture(tmp_path)
    )
    from cdmw.services import mesh_rust_authoring

    original_texture_payloads = mesh_rust_authoring._mesh_texture_payloads
    synthesis_flags: list[bool] = []

    def recording_texture_payloads(*args: object, **kwargs: object):
        synthesis_flags.append(bool(kwargs.get("enable_material_synthesis", True)))
        return original_texture_payloads(*args, **kwargs)

    monkeypatch.setattr(
        mesh_rust_authoring,
        "_mesh_texture_payloads",
        recording_texture_payloads,
    )
    direct_packages = []
    full = build_or_lookup_rust_preview_package(
        source,
        cache_root=tmp_path / "cache",
        archive_identity="helmet-progressive",
        cache_mode="balanced",
        max_bytes=64 * 1024 * 1024,
        target_bytes=48 * 1024 * 1024,
        fast_package_ready=direct_packages.append,
    )

    assert synthesis_flags == [False]
    assert direct_packages == []
    full_manifest = json.loads(full.manifest_path.read_text(encoding="utf-8"))
    assert full_manifest["texture_status"]["quality"] == "full"
    assert full_manifest["preview_core_material_graph"]["resources_included"] is True
    from cdmw.services.mesh_rust_preview_cache import rust_preview_overlays_from_preview_core_package
    ordinary = build_rust_preview_package_from_preview_core(
        source, output_package_dir=tmp_path / "ordinary-full",
        preview_overlays=rust_preview_overlays_from_preview_core_package(source),
    )
    ordinary_manifest = json.loads(ordinary.manifest_path.read_text(encoding="utf-8"))
    ordinary_manifest["session_id"] = full_manifest["session_id"]
    ordinary_manifest["state"]["preview_scene"]["session_id"] = (
        full_manifest["state"]["preview_scene"]["session_id"]
    )
    assert full_manifest == ordinary_manifest
    assert validate_rust_preview_package(full.package_dir) == ()

    warm_callbacks = []
    warm = build_or_lookup_rust_preview_package(
        source,
        cache_root=tmp_path / "cache",
        archive_identity="helmet-progressive",
        cache_mode="balanced",
        max_bytes=64 * 1024 * 1024,
        target_bytes=48 * 1024 * 1024,
        fast_package_ready=warm_callbacks.append,
    )
    assert warm.package_dir == full.package_dir
    assert warm_callbacks == []


@pytest.mark.parametrize("failure", ("cancel", "copy", "changed", "source"))
def test_full_material_promotion_preserves_direct_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str,
) -> None:
    import threading
    from cdmw.domain.cancellation import RunCancelled
    from cdmw.services import mesh_rust_preview_promotion as promotion

    source, *_ = _write_schema8_preview_core_fixture(tmp_path)
    direct = build_rust_preview_package_from_preview_core(
        source, output_package_dir=tmp_path / "direct", material_quality="direct"
    )
    original_manifest = direct.manifest_path.read_bytes()
    native = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    stop = threading.Event()
    original_copy = promotion.shutil.copyfile

    def unavailable_link(*_args):
        raise OSError("hard links unavailable on this volume")

    monkeypatch.setattr(promotion.os, "link", unavailable_link)

    def copy_with_failure(src, dst):
        if failure == "copy":
            raise OSError("injected copy failure")
        result = original_copy(src, dst)
        if failure == "cancel":
            stop.set()
        elif failure == "changed":
            Path(dst).write_bytes(b"changed during copy")
        return result

    monkeypatch.setattr(promotion.shutil, "copyfile", copy_with_failure)
    if failure == "source":
        native["material_conservation"]["declared_parameter_count"] = 999
    destination = tmp_path / "full"
    expected_error, message = {
        "cancel": (RunCancelled, "cancelled"),
        "copy": (OSError, "injected copy failure"),
        "changed": (ValueError, "preview resource size does not match"),
        "source": (ValueError, "Direct preview does not match"),
    }[failure]
    with pytest.raises(expected_error, match=message):
        promotion.promote_rust_preview_package_from_preview_core(
            direct, source, source_manifest=native,
            output_package_dir=destination, cancelled=stop.is_set,
        )
    assert not destination.exists()
    assert not list(tmp_path.glob(".rust-preview-*"))
    assert direct.manifest_path.read_bytes() == original_manifest
    assert validate_rust_preview_package(direct.package_dir) == ()


@pytest.mark.parametrize("links_available", (True, False))
def test_full_material_promotion_reuses_immutable_files(tmp_path, monkeypatch, links_available):
    from cdmw.services import mesh_rust_preview_promotion as promotion

    source, *_ = _write_schema8_preview_core_fixture(tmp_path)
    direct = build_rust_preview_package_from_preview_core(
        source, output_package_dir=tmp_path / "direct", material_quality="direct")
    before = json.loads(direct.manifest_path.read_text(encoding="utf-8"))
    if not links_available:
        def unavailable(*_args):
            raise OSError("different volume")
        monkeypatch.setattr(promotion.os, "link", unavailable)
    full = promotion.promote_rust_preview_package_from_preview_core(
        direct, source, source_manifest=json.loads((source / "manifest.json").read_text(encoding="utf-8")),
        output_package_dir=tmp_path / "full")
    for name in promotion._resource_names(before):
        original, promoted = direct.package_dir / name, full.package_dir / name
        assert original.read_bytes() == promoted.read_bytes()
        assert (original.stat().st_ino == promoted.stat().st_ino) is links_available
    assert validate_rust_preview_package(full.package_dir) == ()


def test_native_material_rebasing_preserves_caller_parameters(tmp_path: Path) -> None:
    from cdmw.services.mesh_rust_preview_package import _rebased_preview_core_batch
    from cdmw.services.mesh_dotnet_material_bindings import apply_dotnet_native_material_batch_binding

    (tmp_path / "texture.dds").write_bytes(b"DDS fixture")
    raw = {"dds_textures": {"material_inputs": [{
        "source_path": "texture.dds", "slot": "base", "parameter_name": "_baseColorTexture",
        "material_parameters": [{"parameter_kind": "float", "parameter_name": "_roughness", "numeric_value": 0.5}],
    }]}}
    original = copy.deepcopy(raw)
    rebased = _rebased_preview_core_batch(tmp_path, raw)
    target = SubMesh(name="material")
    assert apply_dotnet_native_material_batch_binding(target, rebased)
    assert target.preview_material_texture_inputs[0].source_dds_path == str(tmp_path / "texture.dds")
    target.preview_material_texture_inputs[0].material_parameters[0].numeric_value = 0.7
    assert raw == original


@pytest.mark.parametrize("quality", ("direct", "full"))
@pytest.mark.parametrize("has_detail", (False, True))
@pytest.mark.parametrize("source_format", ("pac", "pam", "pamlod"))
def test_preview_core_preserves_untextured_base_without_a_wrapper(
    tmp_path: Path, quality: str, has_detail: bool, source_format: str,
) -> None:
    source, *_ = _write_schema8_preview_core_fixture(tmp_path)
    source_manifest = source / "manifest.json"
    native = json.loads(source_manifest.read_text(encoding="utf-8"))
    native["format"] = source_format
    native["source_path"] = f"fixture/model.{source_format}"
    batch = native["batches"][0]
    detail = dict(batch["material_layers"][0], layer_role="detail")
    # make_base_material_layer emits this sentinel when all global maps are absent,
    # including models whose visible textures belong only to detail layers.
    batch["material_layers"] = [{
        "owner_wrapper_item_id": "",
        "material_wrapper_index": -1,
        "layer_role": "base",
        "mask_channel": "r",
        "source_parameter": "",
        "mask_parameter": "",
        "weight": 1.0,
        "tint": [0.2, 0.3, 0.4, 1.0],
    }]
    batch["dds_textures"] = {}
    if has_detail:
        batch["material_layers"].append(detail)
    source_manifest.write_text(json.dumps(native), encoding="utf-8")

    package = build_rust_preview_package_from_preview_core(
        source, output_package_dir=tmp_path / "package", material_quality=quality,
    )

    assert validate_rust_preview_package(package.package_dir) == ()
    manifest = json.loads(package.manifest_path.read_text(encoding="utf-8"))
    layers = manifest["preview_core_material_graph"]["materials"][0]["layers"]
    assert layers[0]["owner_wrapper_item_id"] == ""
    assert layers[0]["material_wrapper_index"] == 0
    assert layers[0]["tint"] == [0.2, 0.3, 0.4, 1.0]
    assert layers[0]["diffuse"] is None
    assert len(layers) == (2 if has_detail else 1)
    if has_detail:
        assert layers[1]["owner_wrapper_item_id"] == "fixture-wrapper-1"
        assert layers[1]["material_wrapper_index"] == 0
        assert (layers[1]["diffuse"] is not None) == (quality == "full")


@pytest.mark.parametrize("quality", ("direct", "full"))
@pytest.mark.parametrize("damage", ("missing_owner", "negative_wrapper", "missing_wrapper"))
def test_preview_core_rejects_textured_layer_without_valid_ownership(
    tmp_path: Path, quality: str, damage: str,
) -> None:
    source, *_ = _write_schema8_preview_core_fixture(tmp_path)
    source_manifest = source / "manifest.json"
    native = json.loads(source_manifest.read_text(encoding="utf-8"))
    layer = native["batches"][0]["material_layers"][0]
    if damage == "missing_owner":
        layer["owner_wrapper_item_id"] = ""
    elif damage == "negative_wrapper":
        layer["material_wrapper_index"] = -1
    else:
        del layer["material_wrapper_index"]
    source_manifest.write_text(json.dumps(native), encoding="utf-8")

    with pytest.raises(ValueError, match="identity"):
        build_rust_preview_package_from_preview_core(
            source, output_package_dir=tmp_path / "package", material_quality=quality,
        )
    assert not (tmp_path / "package").exists()


def test_preview_core_material_conservation_failure_is_not_sent_to_rust(
    tmp_path: Path,
) -> None:
    source, _geometry, _identity, _texture = _write_schema8_preview_core_fixture(
        tmp_path
    )
    source_manifest_path = source / "manifest.json"
    source_manifest = json.loads(source_manifest_path.read_text(encoding="utf-8"))
    source_manifest["material_conservation"]["conserved"] = False
    source_manifest["material_conservation"]["findings"] = [
        "cross_owner_binding:fixture"
    ]
    source_manifest_path.write_text(json.dumps(source_manifest), encoding="utf-8")

    with pytest.raises(ValueError, match="conserved Preview Core material graph"):
        build_rust_preview_package_from_preview_core(
            source,
            output_package_dir=tmp_path / "rejected",
        )


def test_python_model_preview_uses_the_same_direct_then_full_cache_contract(
    tmp_path: Path,
) -> None:
    model = ModelPreviewData(
        path="imported/model.fbx",
        format="fbx",
        meshes=[
            ModelPreviewMesh(
                material_name="imported",
                positions=[(-0.5, -0.5, 0.0), (0.5, -0.5, 0.0), (0.0, 0.5, 0.0)],
                normals=[(0.0, 0.0, 1.0)] * 3,
                texture_coordinates=[(0.0, 1.0), (1.0, 1.0), (0.5, 0.0)],
                indices=[0, 1, 2],
            )
        ],
    )
    direct_packages = []

    full = build_or_lookup_rust_preview_package_from_model(
        model,
        cache_root=tmp_path / "cache",
        archive_identity="new-item-imported",
        cache_mode="balanced",
        max_bytes=64 * 1024 * 1024,
        target_bytes=48 * 1024 * 1024,
        fast_package_ready=direct_packages.append,
    )

    assert len(direct_packages) == 1
    direct_manifest = json.loads(
        direct_packages[0].manifest_path.read_text(encoding="utf-8")
    )
    full_manifest = json.loads(full.manifest_path.read_text(encoding="utf-8"))
    assert direct_manifest["texture_status"]["quality"] == "direct"
    assert full_manifest["texture_status"]["quality"] == "full"
    assert direct_packages[0].package_dir != full.package_dir


def test_renderer_reconstruction_reapplies_live_materials_before_health_check() -> None:
    source = (ROOT / "tools/rust_mesh_lab/apps/cdmw_mesh_lab/src/cdmw_preview.rs").read_text(encoding="utf-8")
    restore = source.split("fn restore_renderer(", 1)[1].split("fn renderer_failed(", 1)[0]
    assert restore.index(".configure_renderer()") < restore.index("self.apply_material_parameters()")
    assert restore.index("self.apply_material_parameters()") < restore.index(".check_health()")


def test_gpu_startup_errors_use_the_paused_renderer_failure_protocol() -> None:
    source = (ROOT / "tools/rust_mesh_lab/apps/cdmw_mesh_lab/src/cdmw_preview.rs").read_text(encoding="utf-8")
    resumed = source.split("fn resumed(", 1)[1].split("fn window_event(", 1)[0]
    gpu_startup = resumed.split("let renderer = match", 1)[1].split("let has_explicit_camera", 1)[0]
    assert "self.renderer_failed(error.to_string())" in gpu_startup
    assert "self.renderer_failed(error)" in gpu_startup
    assert "self.exit_requested = true" not in gpu_startup
    # The renderer goes through make_renderer (P4 V5: another viewport draws on the engine's device).
    assert resumed.index("self.window = Some(window.clone())") < resumed.index("self.make_renderer(")


def test_hidden_preview_retains_renderer_until_the_idle_release_is_due() -> None:
    source = (ROOT / "tools/rust_mesh_lab/apps/cdmw_mesh_lab/src/cdmw_preview.rs").read_text(encoding="utf-8")
    hide = source.split('"deactivate_request" => {', 1)[1].split('"reembed_request" =>', 1)[0]
    assert "self.renderer = None" not in hide
    assert "self.renderer_idle.pause(Instant::now())" in hide
    idle = source.split("fn about_to_wait(", 1)[1].split("#[cfg(test)]", 1)[0]
    # The release is due against this frame's clock (0e514bbe4 reads it once into `now`).
    assert "let now = Instant::now();" in idle and "self.renderer_idle.take_due(now)" in idle
    assert ".chain(self.renderer_idle.release_at)" in idle


def test_compiled_preview_contract_declares_the_complete_runtime_surface() -> None:
    source = (
        ROOT / "tools/rust_mesh_lab/apps/cdmw_mesh_lab/src/cdmw_preview.rs"
    ).read_text(encoding="utf-8")
    assert '"viewport_only": true' in source
    assert '"read_only_mutations_rejected": true' in source
    for capability in RUST_PREVIEW_REQUIRED_CAPABILITIES:
        assert f'"{capability}"' in source
    for capability in (
        "semantic_framing_v1",
        "gpu_scene_transforms_v1",
        "full_gizmo_handles_v1",
        "camera_navigator_v1",
        "lighting_presets_v1",
        "textured_effect_particles_v1",
    ):
        assert f'"{capability}"' in source
    for command in (
        "package_load_request",
        "canonical_view_request",
        "presentation_state_update",
        "overlay_state_update",
        "scene_state_update",
        "material_parameter_update",
        "capture_request",
        "preview_vertex_update",
        "preview_triangle_update",
        "selection_update",
    ):
        assert f'"{command}"' in source


def test_release_paths_reject_and_never_stage_vortice_payloads() -> None:
    spec = (ROOT / "CrimsonDesertModWorkbench.spec").read_text(encoding="utf-8")
    build = (ROOT / "build_pyside6_app.ps1").read_text(encoding="utf-8")
    workflow = (ROOT / ".github/workflows/windows-build.yml").read_text(
        encoding="utf-8"
    )
    assert "Retired Vortice preview payload was collected" in spec
    assert "Vortice*.dll" not in spec  # matcher is lower-case and generic
    for retired_module in (
        "cdmw.rendering.native_preview_package",
        "cdmw.rendering.native_preview_package_writer",
        "cdmw.services.mesh_dotnet_preview_package",
        "cdmw.services.native_dotnet_preview_adapter",
    ):
        # Commit 395fbc70a deleted these retired Vortice adapters from source altogether.
        assert not (ROOT / (retired_module.replace(".", "/") + ".py")).exists()
    for source in (build, workflow):
        assert "dotnet_mesh_editor_experiment" not in source
        assert "cdmw-mesh-dotnet-editor" not in source
        assert "D3D11MaterialShaders.hlsl" not in source


def test_active_rust_material_and_preview_paths_have_no_vortice_launcher() -> None:
    for relative in (
        "cdmw/services/mesh_rust_authoring.py",
        "cdmw/services/mesh_rust_preview_package.py",
        "cdmw/services/mesh_rust_preview_cache.py",
        "cdmw/ui/preview/dotnet_session.py",
    ):
        source = (ROOT / relative).read_text(encoding="utf-8-sig")
        assert "resolve_mesh_dotnet_experiment_editor" not in source
        assert "mesh_dotnet_experiment_command" not in source
        assert "--export-material-layer-composites" not in source


@pytest.mark.parametrize("durable", [True, False])
def test_session_material_resource_shares_the_cache_file(tmp_path, durable):
    import os

    from cdmw.services import mesh_rust_preview_package as owner
    from cdmw.services.mesh_rust_authoring import _session_root_identity

    package = tmp_path / "session"
    package.mkdir()
    source = tmp_path / "cache" / "layer.dds"
    source.parent.mkdir()
    payload = b"DDS " + b"m" * 70_000
    source.write_bytes(payload)
    resources = {}

    reference, next_index, aggregate = owner._copy_preview_core_material_resource(
        package, source, expected_root_identity=_session_root_identity(package),
        resources=resources, next_index=0, aggregate_bytes=0, cancelled=None, durable=durable,
    )

    published = package / reference["path"]
    assert reference["sha256"] == hashlib.sha256(payload).hexdigest().upper()
    assert (next_index, aggregate) == (1, len(payload))
    assert published.read_bytes() == payload
    # The cache's DDS files are never changed in place, so durable cache packages and
    # editor sessions on the same volume both share the file instead of copying it.
    assert os.path.samefile(source, published)
    assert sorted(path.name for path in package.iterdir()) == [reference["path"]]


def test_real_over_16mib_effects_overlay_spills_and_validates(tmp_path: Path) -> None:
    texture = b"DDS " + bytes(range(124))
    digest = hashlib.sha256(texture).hexdigest()
    # Real compact effects_overlay over 16 MiB without patching the limit.
    large_overlay = {
        "schema": 1,
        "emitters": [{"name": "dense_surface", "spawn_volume_type": 6}],
        "spawn_surfaces": {
            "item": {
                "vertices": [[0.123456, 0.234567, 0.345678]] * 620_000,
                "normals": [[0.0, 1.0, 0.0]],
                "faces": [[0, 0, 0]],
                "areas": [0.5],
            }
        },
    }
    package = build_rust_preview_package(
        _triangle(),
        output_package_dir=tmp_path / "large-effect-package",
        include_material_resources=False,
        effects_overlay=large_overlay,
        effect_texture_resources={"effect/texture/fire_a.dds": texture},
    )

    manifest_bytes = package.manifest_path.read_bytes()
    assert len(manifest_bytes) < 16 * 1024
    manifest = json.loads(manifest_bytes.decode("utf-8"))
    assert "effects_overlay" not in manifest["state"]["preview_scene"]
    overlay_ref = manifest["effects_overlay_file"]
    assert overlay_ref["path"] == "effects_overlay.json"
    assert overlay_ref["byte_length"] > 16 * 1024 * 1024
    assert (package.package_dir / "effects_overlay.json").stat().st_size == overlay_ref["byte_length"]
    overlay = json.loads((package.package_dir / "effects_overlay.json").read_text(encoding="utf-8"))
    assert overlay["texture_files"] == {"effect/texture/fire_a.dds": f"effect_textures/{digest}.dds"}
    assert validate_rust_preview_package(package.package_dir, hash_unverified=True) == ()
    assert validate_rust_preview_package(package.package_dir, hash_unverified=False) == ()

    # Conflicting inline + external overlay must fail validation.
    conflicting = copy.deepcopy(manifest)
    conflicting["state"]["preview_scene"]["effects_overlay"] = {"schema": 1}
    package.manifest_path.write_text(json.dumps(conflicting), encoding="utf-8")
    assert validate_rust_preview_package(package.package_dir, hash_unverified=True) != ()
