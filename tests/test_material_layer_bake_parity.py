from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from PIL import Image

from cdmw.modding.material_layer_bake import bake_preview_core_material
from cdmw.modding.mesh_interchange_materials import interchange_material
from cdmw.services.blender_bridge.package import sync_normal_space_from_sidecar


def _write_png(path: Path, rgba: tuple[int, int, int, int] | np.ndarray, *, size: tuple[int, int] = (32, 32)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(rgba, np.ndarray):
        img = Image.fromarray(rgba.astype(np.uint8), "RGBA")
    else:
        arr = np.zeros((size[1], size[0], 4), dtype=np.uint8)
        arr[..., 0] = rgba[0]
        arr[..., 1] = rgba[1]
        arr[..., 2] = rgba[2]
        arr[..., 3] = rgba[3]
        img = Image.fromarray(arr, "RGBA")
    img.save(path, format="PNG")
    return path


def _param(
    name: str,
    value: object,
    *,
    scope: str = "scope",
    owner: str = "owner",
    index: int = 0,
    resolved_source_path: object | None = None,
) -> dict[str, object]:
    row: dict[str, object] = {
        "component_scope_id": scope,
        "owner_wrapper_item_id": owner,
        "material_wrapper_index": index,
        "parameter_name": name,
    }
    if resolved_source_path is not None:
        row["resolved_source_path"] = str(resolved_source_path)
    if isinstance(value, int) and not isinstance(value, bool):
        row["integer_value"] = value
    else:
        row["value"] = value
    return row


def test_legacy_dye_only_shades_over_mask_and_leaves_factor_neutral(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    base_diff = _write_png(pkg / "base.png", (200, 200, 200, 255), size=(64, 64))
    base_norm = _write_png(pkg / "norm.png", (128, 128, 255, 255), size=(64, 64))
    mask = _write_png(pkg / "mask.png", (255, 0, 0, 128), size=(32, 32))
    (pkg / "manifest.json").write_text("{}", encoding="utf-8")

    source = {
        "package": str(pkg / "manifest.json"),
        "cull_back_faces": False,
        "batch": {
            "shader_family": "SkinnedMeshStandard",
            "dds_textures": {
                "base": {"source_path": str(base_diff)},
                "normal": {"source_path": str(base_norm)},
            },
            "material_layers": [
                {
                    "layer_role": "base",
                    "shader_family": "SkinnedMeshStandard",
                    "component_scope_id": "scope",
                    "owner_wrapper_item_id": "owner",
                    "material_wrapper_index": 0,
                    "diffuse_source": str(base_diff),
                    "normal_source": str(base_norm),
                },
            ],
        },
        "conservation": {
            "parameters": [
                _param("_maskTexture", str(mask), resolved_source_path=mask),
                _param("_dyeingColorMaskR", "#347de7ff"),
            ],
        },
    }

    baked = bake_preview_core_material(source, cache_dir=tmp_path / "cache")
    assert baked.get("base_path")
    with Image.open(baked["base_path"]) as img:
        assert img.size == (64, 64)
        px = np.asarray(img.convert("RGB"), dtype=np.float32)
    # Royal blue seed should shift mean pixel blue strongly above red.
    assert px[..., 2].mean() > px[..., 0].mean() + 60.0

    # Inject cached dir into source via package path or pre-baked files; here point submesh
    # package at cache parent so _preview_core_material_texture_slots_with_meta writes beside pkg.
    submesh = SimpleNamespace(
        name="Cloak",
        preview_native_material_overrides={"preview_core_material_source": source},
        preview_diffuse_texture_path=base_diff,
        preview_normal_texture_path=base_norm,
        preview_material_texture_path=None,
        preview_specular_texture_path=None,
        diffuse_texture_path=base_diff,
        diffuse_texture_tint=(0.2, 0.2, 0.8, 1.0),
    )
    mat = interchange_material(submesh)
    assert mat["pbrMetallicRoughness"]["baseColorFactor"] == [1.0, 1.0, 1.0, 1.0]
    assert mat["doubleSided"] is True
    assert Path(mat["textures"]["baseColorTexture"]["path"]).parent == (pkg / "baked_layers").resolve()


def test_legacy_unauthored_detail_does_not_overwrite_albedo_and_keeps_base_size(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    base_diff = _write_png(pkg / "base.png", (210, 210, 210, 255), size=(128, 64))
    base_norm = _write_png(pkg / "norm.png", (128, 128, 255, 255), size=(128, 64))
    # Detail diffuse intentionally bright green so accidental blending is obvious.
    det_diff = _write_png(pkg / "det_diff.png", (0, 255, 0, 255), size=(32, 32))
    det_norm = _write_png(pkg / "det_norm.png", (200, 128, 255, 255), size=(32, 32))
    mask = _write_png(pkg / "mask.png", (255, 0, 0, 128), size=(16, 16))

    source = {
        "package": str(pkg / "manifest.json"),
        "batch": {
            "shader_family": "SkinnedMeshStandard",
            "material_layers": [
                {
                    "layer_role": "base",
                    "shader_family": "SkinnedMeshStandard",
                    "component_scope_id": "scope",
                    "owner_wrapper_item_id": "owner",
                    "material_wrapper_index": 0,
                    "diffuse_source": str(base_diff),
                    "normal_source": str(base_norm),
                },
                {
                    "layer_role": "detail",
                    "mask_channel": "r",
                    "component_scope_id": "scope",
                    "owner_wrapper_item_id": "owner",
                    "material_wrapper_index": 0,
                    "diffuse_source": str(det_diff),
                    "normal_source": str(det_norm),
                    "mask_source": str(mask),
                },
            ],
        },
        "conservation": {
            # NOTE: NO _detailDiffuseMaskR in conservation -> colour_authored is False!
            "parameters": [
                _param("_maskTexture", str(mask), resolved_source_path=mask),
                _param("_dyeingColorMaskR", "#f03c2cff"),
            ],
        },
    }

    baked = bake_preview_core_material(source, cache_dir=tmp_path / "cache")
    assert baked.get("base_path")
    assert baked.get("normal_path")
    with Image.open(baked["base_path"]) as img:
        assert img.size == (128, 64)
        px = np.asarray(img.convert("RGB"), dtype=np.float32)
    # Red dye applied, NOT bright green detail diffuse!
    assert px[..., 0].mean() > px[..., 1].mean() + 60.0
    assert px[..., 0].mean() > px[..., 2].mean() + 60.0


def test_legacy_authored_detail_bakes_detail_and_overrides_unbaked_material_slot(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    base_diff = _write_png(pkg / "base.png", (180, 180, 180, 255), size=(64, 64))
    base_norm = _write_png(pkg / "norm.png", (128, 128, 255, 255), size=(64, 64))
    base_mat = _write_png(pkg / "base_mat.png", (255, 180, 0, 255), size=(64, 64))
    det_diff = _write_png(pkg / "det_diff.png", (40, 200, 60, 255), size=(64, 64))
    det_mat = _write_png(pkg / "det_mat.png", (255, 50, 220, 255), size=(64, 64))
    mask = _write_png(pkg / "mask.png", (255, 0, 0, 128), size=(32, 32))

    source = {
        "package": str(pkg / "manifest.json"),
        "batch": {
            "shader_family": "SkinnedMeshStandard",
            "dds_textures": {
                "base": {"source_path": str(base_diff)},
                "normal": {"source_path": str(base_norm)},
                "material": {"source_path": str(base_mat)},
            },
            "material_layers": [
                {
                    "layer_role": "base",
                    "shader_family": "SkinnedMeshStandard",
                    "component_scope_id": "scope",
                    "owner_wrapper_item_id": "owner",
                    "material_wrapper_index": 0,
                    "diffuse_source": str(base_diff),
                    "normal_source": str(base_norm),
                    "material_source": str(base_mat),
                },
                {
                    "layer_role": "detail",
                    "mask_channel": "r",
                    "component_scope_id": "scope",
                    "owner_wrapper_item_id": "owner",
                    "material_wrapper_index": 0,
                    "diffuse_source": str(det_diff),
                    "material_source": str(det_mat),
                    "mask_source": str(mask),
                },
            ],
        },
        "conservation": {
            "parameters": [
                _param("_detailDiffuseMaskR", ""),  # empty string still counts as authored!
            ],
        },
    }

    submesh = SimpleNamespace(
        name="AuthoredCloth",
        preview_native_material_overrides={"preview_core_material_source": source},
        preview_diffuse_texture_path=base_diff,
        preview_normal_texture_path=base_norm,
        preview_material_texture_path=base_mat,
        preview_specular_texture_path=None,
    )
    mat = interchange_material(submesh)
    orm_path = Path(mat["textures"]["metallicRoughnessTexture"]["path"])
    assert orm_path != base_mat
    with Image.open(orm_path) as orm_img:
        orm_px = np.asarray(orm_img.convert("RGB"), dtype=np.float32)
    # Detail material metalness ~220 replaces base 0 -> blue channel near 220.
    assert orm_px[..., 2].mean() > 180.0


def test_ver2_overlay_symbol_scratches_and_normal_map(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    base_diff = _write_png(pkg / "base.png", (160, 160, 160, 255), size=(64, 64))
    base_norm = _write_png(pkg / "norm.png", (128, 128, 255, 255), size=(64, 64))
    base_mat = _write_png(pkg / "mat.png", (255, 160, 20, 255), size=(64, 64))
    det_diff = _write_png(pkg / "det_diff.png", (170, 170, 170, 255), size=(64, 64))
    det_norm = _write_png(pkg / "det_norm.png", (220, 128, 255, 255), size=(64, 64))
    det_mat = _write_png(pkg / "det_mat.png", (255, 80, 200, 255), size=(64, 64))
    blend_mask = _write_png(pkg / "blend_mask.png", (255, 0, 0, 0), size=(64, 64))
    overlay_tex = _write_png(pkg / "overlay.png", (20, 40, 220, 200), size=(64, 64))
    sym_diff = _write_png(pkg / "sym.png", (220, 180, 40, 255), size=(64, 64))
    sym_norm = _write_png(pkg / "sym_norm.png", (128, 220, 255, 255), size=(64, 64))

    source = {
        "package": str(pkg / "manifest.json"),
        "batch": {
            "shader_family": "SkinnedMeshStandard_Ver2",
            "material_layers": [
                {
                    "layer_role": "base",
                    "shader_family": "SkinnedMeshStandard_Ver2",
                    "component_scope_id": "s",
                    "owner_wrapper_item_id": "o",
                    "material_wrapper_index": 0,
                    "diffuse_source": str(base_diff),
                    "normal_source": str(base_norm),
                    "material_source": str(base_mat),
                },
                {
                    "layer_role": "detail",
                    "shader_family": "SkinnedMeshStandard_Ver2",
                    "mask_channel": "r",
                    "mask_parameter": "_colorBlendingMaskTexture",
                    "component_scope_id": "s",
                    "owner_wrapper_item_id": "o",
                    "material_wrapper_index": 0,
                    "mask_source": str(blend_mask),
                    "diffuse_source": str(det_diff),
                    "normal_source": str(det_norm),
                    "material_source": str(det_mat),
                    "tint": [0.9, 0.2, 0.2, 1.0],
                    "layer_mode": 4,
                    "scratch_steps": [0.2, 0.5],
                    "metalness": 0.8,
                    "roughness": 0.3,
                },
                {
                    "layer_role": "overlay",
                    "source_parameter": "_overlayColorTexture",
                    "component_scope_id": "s",
                    "owner_wrapper_item_id": "o",
                    "material_wrapper_index": 0,
                    "diffuse_source": str(overlay_tex),
                    "blend_flags": 1,
                },
                {
                    "layer_role": "overlay",
                    "source_parameter": "_detailDiffuseBlend",
                    "component_scope_id": "s",
                    "owner_wrapper_item_id": "o",
                    "material_wrapper_index": 0,
                    "diffuse_source": str(sym_diff),
                    "normal_source": str(sym_norm),
                    "tint": [1.0, 0.85, 0.4, 1.0],
                    "blend_opacity": 0.9,
                    "blend_flags": 1 | 2,
                },
            ],
        },
    }

    baked = bake_preview_core_material(source, cache_dir=tmp_path / "cache")
    assert baked.get("base_path")
    assert baked.get("metallic_roughness_path")
    assert baked.get("normal_path")
    with Image.open(baked["normal_path"]) as norm_img:
        norm_px = np.asarray(norm_img.convert("RGB"), dtype=np.float32)
    # Combined detail + symbol normal tilts X and Y channels well off neutral 128.
    assert abs(float(norm_px[..., 0].mean()) - 128.0) > 10.0
    assert abs(float(norm_px[..., 1].mean()) - 128.0) > 10.0


def test_blend_height_eye_skin_and_hair_modes(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    base_diff = _write_png(pkg / "base.png", (190, 150, 130, 255), size=(32, 32))
    base_norm = _write_png(pkg / "norm.png", (128, 128, 255, 255), size=(32, 32))
    base_mat = _write_png(pkg / "mat.png", (255, 240, 200, 255), size=(32, 32))
    base_height = _write_png(pkg / "h.png", (128, 128, 128, 255), size=(32, 32))
    det_diff = _write_png(pkg / "det.png", (40, 90, 210, 255), size=(32, 32))
    det_norm = _write_png(pkg / "det_n.png", (190, 128, 255, 255), size=(32, 32))
    det_height = _write_png(pkg / "det_h.png", (255, 255, 255, 255), size=(32, 32))
    mask = _write_png(pkg / "mask.png", (255, 0, 0, 128), size=(32, 32))

    # Mode 5: BlendHeight
    bh_baked = bake_preview_core_material(
        {
            "package": str(pkg / "manifest.json"),
            "batch": {
                "shader_family": "BlendHeightStandard",
                "material_layers": [
                    {
                        "layer_role": "base",
                        "shader_family": "BlendHeightStandard",
                        "diffuse_source": str(base_diff),
                        "normal_source": str(base_norm),
                        "material_source": str(base_mat),
                        "height_source": str(base_height),
                    },
                    {
                        "layer_role": "detail",
                        "mask_channel": "r",
                        "diffuse_source": str(det_diff),
                        "normal_source": str(det_norm),
                        "height_source": str(det_height),
                        "mask_source": str(mask),
                    },
                ],
            },
        },
        cache_dir=tmp_path / "c1",
    )
    assert bh_baked.get("base_path") and bh_baked.get("normal_path")

    # Mode 3: Eye
    iris = _write_png(pkg / "iris.png", (60, 170, 220, 255), size=(32, 32))
    pupil = _write_png(pkg / "pupil.png", (5, 5, 5, 255), size=(32, 32))
    eye_baked = bake_preview_core_material(
        {
            "package": str(pkg / "manifest.json"),
            "batch": {
                "shader_family": "SkinnedMeshEye",
                "material_layers": [
                    {
                        "layer_role": "base",
                        "shader_family": "SkinnedMeshEye",
                        "diffuse_source": str(base_diff),
                        "normal_source": str(base_norm),
                        "material_source": str(base_mat),
                    },
                    {"layer_role": "overlay", "source_parameter": "_irisDiffuseTexture", "diffuse_source": str(iris)},
                    {"layer_role": "overlay", "source_parameter": "_pupilTexture", "diffuse_source": str(pupil)},
                ],
            },
        },
        cache_dir=tmp_path / "c2",
    )
    assert eye_baked.get("base_path")

    # Skin non-metallic clamping (G <= 0.7, B == 0)
    skin_baked = bake_preview_core_material(
        {
            "package": str(pkg / "manifest.json"),
            "batch": {
                "shader_family": "SkinnedMeshSkin",
                "material_layers": [
                    {
                        "layer_role": "base",
                        "shader_family": "SkinnedMeshSkin",
                        "shader_rule": "skin",
                        "diffuse_source": str(base_diff),
                        "material_source": str(base_mat),
                    }
                ],
            },
        },
        cache_dir=tmp_path / "c3",
    )
    assert skin_baked.get("metallic_roughness_path")
    with Image.open(skin_baked["metallic_roughness_path"]) as orm_img:
        orm_px = np.asarray(orm_img.convert("RGB"), dtype=np.uint8)
    assert int(orm_px[..., 2].max()) == 0
    assert int(orm_px[..., 1].max()) <= 179  # 0.7 * 255 = 178.5

    # Hair dye
    hair_baked = bake_preview_core_material(
        {
            "package": str(pkg / "manifest.json"),
            "batch": {
                "shader_family": "SkinnedMeshHair",
                "material_layers": [
                    {
                        "layer_role": "base",
                        "shader_family": "SkinnedMeshHair",
                        "shader_rule": "hair",
                        "component_scope_id": "s",
                        "owner_wrapper_item_id": "o",
                        "material_wrapper_index": 0,
                        "diffuse_source": str(base_diff),
                        "material_source": str(base_mat),
                    }
                ],
            },
            "conservation": {
                "parameters": [_param("_hairDyeingColor", "#e03030ff", scope="s", owner="o", index=0)]
            },
        },
        cache_dir=tmp_path / "c4",
    )
    assert hair_baked.get("base_path") and hair_baked.get("metallic_roughness_path")


def test_alpha_cutout_double_sided_and_sidecar_normal_space_sync(tmp_path: Path) -> None:
    diff = _write_png(tmp_path / "cut.png", (180, 180, 180, 255), size=(16, 16))
    pc_submesh = SimpleNamespace(
        name="BeltCutout",
        preview_alpha_mode="alpha_cutout",
        preview_native_material_overrides={
            "alpha_threshold": 0.08,
            "preview_core_material_source": {
                "cull_back_faces": False,
                "batch": {
                    "alpha_mode": "alpha_cutout",
                    "alpha_threshold": 0.08,
                    "dds_textures": {"base": {"source_path": str(diff)}},
                },
            },
        },
        preview_diffuse_texture_path=diff,
    )
    mat_pc = interchange_material(pc_submesh)
    assert mat_pc["alphaMode"] == "MASK"
    assert abs(float(mat_pc["alphaCutoff"]) - 0.08) < 1e-6
    assert mat_pc["doubleSided"] is True

    plain_submesh = SimpleNamespace(name="PlainMesh", preview_alpha_mode="opaque", preview_double_sided=False)
    mat_plain = interchange_material(plain_submesh)
    assert mat_plain["doubleSided"] is False

    # Sidecar sync reads both lods[0].submeshes and interchange_normal_spaces
    meta = tmp_path / "asset.glb.meta.json"
    meta.write_text(
        json.dumps(
            {
                "lods": [
                    {
                        "submeshes": [
                            {"interchange_material": {"textures": {"normalTexture": {"normal_space": "opengl"}}}},
                            {},
                        ]
                    }
                ],
                "interchange_normal_spaces": ["", "opengl"],
            }
        ),
        encoding="utf-8",
    )
    facts = [
        {"part_index": 0, "normal_space": "directx"},
        {"part_index": 1, "normal_space": "directx"},
    ]
    sync_normal_space_from_sidecar(meta, facts)
    assert facts[0]["normal_space"] == "opengl"
    assert facts[1]["normal_space"] == "opengl"
