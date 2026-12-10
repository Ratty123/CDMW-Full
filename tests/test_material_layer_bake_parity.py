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


def test_ver2_bake_preserves_base_normal_size_over_small_blend_mask(tmp_path: Path) -> None:
    from cdmw.modding.material_layer_bake import DEFAULT_LAYER_BAKE_MAX_SIZE

    assert DEFAULT_LAYER_BAKE_MAX_SIZE == 4096

    pkg = tmp_path / "pkg_norm"
    base_norm_small = _write_png(pkg / "base_n_256.png", (128, 128, 255, 255), size=(256, 256))
    blend_mask_small = _write_png(pkg / "mask_64.png", (255, 0, 0, 255), size=(64, 64))
    det_diff = _write_png(pkg / "det_64.png", (180, 140, 100, 255), size=(64, 64))

    source_no_norm_bake = {
        "package": str(pkg / "manifest.json"),
        "batch": {
            "shader_family": "SkinnedMeshStandard_Ver2",
            "material_layers": [
                {
                    "layer_role": "base",
                    "shader_family": "SkinnedMeshStandard_Ver2",
                    "normal_source": str(base_norm_small),
                },
                {
                    "layer_role": "detail",
                    "shader_family": "SkinnedMeshStandard_Ver2",
                    "mask_channel": "r",
                    "mask_parameter": "_colorBlendingMaskTexture",
                    "mask_source": str(blend_mask_small),
                    "diffuse_source": str(det_diff),
                    "uv_transform": [1.0, 0.0, 0.0, 1.0, 0.0, 0.0],
                    "blend_flags": 15,
                    "blend_opacity": 1.0,
                },
            ],
        },
    }
    baked_small = bake_preview_core_material(source_no_norm_bake, cache_dir=tmp_path / "cache_small")
    assert baked_small.get("base_path")
    with Image.open(baked_small["base_path"]) as img:
        assert img.size == (256, 256)

    # Overwriting base_normal_path at the same path must invalidate the cache even when needs_normal_bake=False.
    inval_cache = tmp_path / "cache_inval"
    inval_norm = pkg / "base_n_inval.png"
    _write_png(inval_norm, (128, 128, 255, 255), size=(512, 512))
    source_inval = {
        "package": str(pkg / "manifest.json"),
        "batch": {
            "shader_family": "SkinnedMeshStandard_Ver2",
            "material_layers": [
                {
                    "layer_role": "base",
                    "shader_family": "SkinnedMeshStandard_Ver2",
                    "normal_source": str(inval_norm),
                },
                {
                    "layer_role": "detail",
                    "shader_family": "SkinnedMeshStandard_Ver2",
                    "mask_channel": "r",
                    "mask_parameter": "_colorBlendingMaskTexture",
                    "mask_source": str(blend_mask_small),
                    "diffuse_source": str(det_diff),
                    "uv_transform": [1.0, 0.0, 0.0, 1.0, 0.0, 0.0],
                    "blend_flags": 15,
                    "blend_opacity": 1.0,
                },
            ],
        },
    }
    baked_inval_512 = bake_preview_core_material(source_inval, cache_dir=inval_cache)
    with Image.open(baked_inval_512["base_path"]) as img:
        assert img.size == (512, 512)
    _write_png(inval_norm, (128, 128, 255, 255), size=(2048, 2048))
    baked_inval_2k = bake_preview_core_material(source_inval, cache_dir=inval_cache)
    with Image.open(baked_inval_2k["base_path"]) as img:
        assert img.size == (2048, 2048)

    base_norm_2k = _write_png(pkg / "base_n_2048.png", (128, 128, 255, 255), size=(2048, 2048))
    blend_mask_512 = _write_png(pkg / "mask_512.png", (255, 0, 0, 255), size=(512, 512))
    det_norm = _write_png(pkg / "det_n_64.png", (190, 128, 255, 255), size=(64, 64))
    source_with_norm_bake = {
        "package": str(pkg / "manifest.json"),
        "batch": {
            "shader_family": "SkinnedMeshStandard_Ver2",
            "material_layers": [
                {
                    "layer_role": "base",
                    "shader_family": "SkinnedMeshStandard_Ver2",
                    "normal_source": str(base_norm_2k),
                },
                {
                    "layer_role": "detail",
                    "shader_family": "SkinnedMeshStandard_Ver2",
                    "mask_channel": "r",
                    "mask_parameter": "_colorBlendingMaskTexture",
                    "mask_source": str(blend_mask_512),
                    "diffuse_source": str(det_diff),
                    "normal_source": str(det_norm),
                    "uv_transform": [1.0, 0.0, 0.0, 1.0, 0.0, 0.0],
                    "blend_flags": 15,
                    "blend_opacity": 1.0,
                },
            ],
        },
    }
    baked_2k = bake_preview_core_material(source_with_norm_bake, cache_dir=tmp_path / "cache_2k")
    assert baked_2k.get("base_path") and baked_2k.get("normal_path")
    with Image.open(baked_2k["base_path"]) as img:
        assert img.size == (2048, 2048)
    with Image.open(baked_2k["normal_path"]) as img:
        assert img.size == (2048, 2048)


def test_ver2_bake_scales_up_for_tiled_detail_and_respects_explicit_max_size(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg_tiled"
    mask = _write_png(pkg / "mask.png", (255, 0, 0, 255), size=(64, 64))

    stripes_128 = np.zeros((128, 128, 4), dtype=np.uint8)
    stripes_128[:, ::2] = (240, 240, 240, 255)
    stripes_128[:, 1::2] = (20, 20, 20, 255)
    det_128 = _write_png(pkg / "det_128.png", stripes_128)

    src_1k = {
        "package": str(pkg / "manifest.json"),
        "batch": {
            "shader_family": "SkinnedMeshStandard_Ver2",
            "material_layers": [
                {"layer_role": "base", "shader_family": "SkinnedMeshStandard_Ver2"},
                {
                    "layer_role": "detail",
                    "shader_family": "SkinnedMeshStandard_Ver2",
                    "mask_channel": "r",
                    "mask_parameter": "_colorBlendingMaskTexture",
                    "mask_source": str(mask),
                    "diffuse_source": str(det_128),
                    "uv_transform": [8.0, 0.0, 0.0, 8.0, 0.0, 0.0],
                    "blend_flags": 15,
                    "blend_opacity": 1.0,
                },
            ],
        },
    }
    baked_1k = bake_preview_core_material(src_1k, cache_dir=tmp_path / "c_1k")
    with Image.open(baked_1k["base_path"]) as img:
        assert img.size == (1024, 1024)
        px = np.asarray(img.convert("RGB"), dtype=np.uint8)
    assert int(px[..., 0].max()) > 200
    assert int(px[..., 0].min()) < 40

    det_512 = _write_png(pkg / "det_512.png", (180, 180, 180, 255), size=(512, 512))
    src_4k = {
        "package": str(pkg / "manifest.json"),
        "batch": {
            "shader_family": "SkinnedMeshStandard_Ver2",
            "material_layers": [
                {"layer_role": "base", "shader_family": "SkinnedMeshStandard_Ver2"},
                {
                    "layer_role": "detail",
                    "shader_family": "SkinnedMeshStandard_Ver2",
                    "mask_channel": "r",
                    "mask_parameter": "_colorBlendingMaskTexture",
                    "mask_source": str(mask),
                    "diffuse_source": str(det_512),
                    "uv_transform": [8.0, 0.0, 0.0, 8.0, 0.0, 0.0],
                    "blend_flags": 15,
                    "blend_opacity": 1.0,
                },
            ],
        },
    }
    baked_4k = bake_preview_core_material(src_4k, cache_dir=tmp_path / "c_4k")
    with Image.open(baked_4k["base_path"]) as img:
        assert img.size == (4096, 4096)

    baked_capped = bake_preview_core_material(src_4k, cache_dir=tmp_path / "c_512", max_size=512)
    with Image.open(baked_capped["base_path"]) as img:
        assert img.size == (512, 512)


def test_bake_anisotropic_detail_does_not_crush_perpendicular_axis_and_skips_inactive_slots(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg_aniso"
    base_diff = _write_png(pkg / "base_256x128.png", (180, 180, 180, 255), size=(256, 128))
    mask = _write_png(pkg / "mask_r_only.png", (255, 0, 0, 255), size=(64, 64))
    det_32 = _write_png(pkg / "det_32.png", (160, 160, 160, 255), size=(32, 32))

    src_aniso = {
        "package": str(pkg / "manifest.json"),
        "batch": {
            "shader_family": "SkinnedMeshStandard_Ver2",
            "material_layers": [
                {"layer_role": "base", "shader_family": "SkinnedMeshStandard_Ver2", "diffuse_source": str(base_diff)},
                {
                    "layer_role": "detail",
                    "shader_family": "SkinnedMeshStandard_Ver2",
                    "mask_channel": "r",
                    "mask_parameter": "_colorBlendingMaskTexture",
                    "mask_source": str(mask),
                    "diffuse_source": str(det_32),
                    "uv_transform": [32.0, 0.0, 0.0, 1.0, 0.0, 0.0],
                    "blend_flags": 15,
                    "blend_opacity": 1.0,
                },
            ],
        },
    }
    baked_aniso = bake_preview_core_material(src_aniso, cache_dir=tmp_path / "c_aniso", max_size=512)
    with Image.open(baked_aniso["base_path"]) as img:
        assert img.size == (512, 128)

    det_64 = _write_png(pkg / "det_64.png", (160, 160, 160, 255), size=(64, 64))
    det_256 = _write_png(pkg / "det_256.png", (90, 90, 90, 255), size=(256, 256))
    src_inactive = {
        "package": str(pkg / "manifest.json"),
        "batch": {
            "shader_family": "SkinnedMeshStandard_Ver2",
            "material_layers": [
                {"layer_role": "base", "shader_family": "SkinnedMeshStandard_Ver2"},
                {
                    "layer_role": "detail",
                    "shader_family": "SkinnedMeshStandard_Ver2",
                    "mask_channel": "r",
                    "mask_parameter": "_colorBlendingMaskTexture",
                    "mask_source": str(mask),
                    "diffuse_source": str(det_64),
                    "uv_transform": [1.0, 0.0, 0.0, 1.0, 0.0, 0.0],
                    "blend_flags": 15,
                    "blend_opacity": 1.0,
                },
                {
                    "layer_role": "detail",
                    "shader_family": "SkinnedMeshStandard_Ver2",
                    "mask_channel": "b",
                    "mask_parameter": "_colorBlendingMaskTexture",
                    "mask_source": str(mask),
                    "diffuse_source": str(det_256),
                    "uv_transform": [16.0, 0.0, 0.0, 16.0, 0.0, 0.0],
                    "blend_flags": 15,
                    "blend_opacity": 1.0,
                },
            ],
        },
    }
    baked_inactive = bake_preview_core_material(src_inactive, cache_dir=tmp_path / "c_inactive")
    with Image.open(baked_inactive["base_path"]) as img:
        assert img.size == (64, 64)


def test_ver2_masked_multi_slot_albedo_normal_orm_and_grime_parity(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg_multi"

    # 3 distinct regions: top-left R, top-right G, bottom B.
    mask_arr = np.zeros((64, 64, 4), dtype=np.uint8)
    mask_arr[:32, :32] = (255, 0, 0, 255)
    mask_arr[:32, 32:] = (0, 255, 0, 255)
    mask_arr[32:, :] = (0, 0, 255, 255)
    mask_p = _write_png(pkg / "mask.png", mask_arr)

    # Sparse grime on R only in rows 0..8, cols 0..16.
    mg_arr = np.zeros((64, 64, 4), dtype=np.uint8)
    mg_arr[:8, :16] = (0, 255, 0, 255)
    mg_p = _write_png(pkg / "mg.png", mg_arr)

    base_n = _write_png(pkg / "base_n.png", (128, 128, 255, 255), size=(64, 64))
    diff_r = _write_png(pkg / "diff_r.png", (140, 140, 140, 255), size=(32, 32))
    diff_g = _write_png(pkg / "diff_g.png", (140, 140, 140, 255), size=(32, 32))
    diff_b = _write_png(pkg / "diff_b.png", (140, 140, 140, 255), size=(32, 32))
    norm_r = _write_png(pkg / "norm_r.png", (220, 128, 255, 255), size=(32, 32))
    norm_g = _write_png(pkg / "norm_g.png", (40, 128, 255, 255), size=(32, 32))
    norm_b = _write_png(pkg / "norm_b.png", (128, 220, 255, 255), size=(32, 32))
    mat_r = _write_png(pkg / "mat_r.png", (255, 40, 230, 255), size=(32, 32))
    mat_g = _write_png(pkg / "mat_g.png", (255, 200, 30, 255), size=(32, 32))
    mat_b = _write_png(pkg / "mat_b.png", (255, 120, 130, 255), size=(32, 32))
    grime_d = _write_png(pkg / "grime_d.png", (20, 15, 10, 255), size=(16, 16))
    grime_m = _write_png(pkg / "grime_m.png", (255, 240, 0, 255), size=(16, 16))

    source = {
        "package": str(pkg / "manifest.json"),
        "batch": {
            "shader_family": "SkinnedMeshStandard_Ver2",
            "material_layers": [
                {"layer_role": "base", "shader_family": "SkinnedMeshStandard_Ver2", "normal_source": str(base_n)},
                {
                    "layer_role": "detail",
                    "shader_family": "SkinnedMeshStandard_Ver2",
                    "mask_channel": "r",
                    "mask_parameter": "_colorBlendingMaskTexture",
                    "mask_source": str(mask_p),
                    "diffuse_source": str(diff_r),
                    "normal_source": str(norm_r),
                    "material_source": str(mat_r),
                    "tint": [0.95, 0.25, 0.2, 1.0],
                    "uv_transform": [2.0, 0.0, 0.0, 2.0, 0.0, 0.0],
                    "blend_flags": 15,
                    "blend_opacity": 1.0,
                },
                {
                    "layer_role": "detail",
                    "shader_family": "SkinnedMeshStandard_Ver2",
                    "mask_channel": "g",
                    "mask_parameter": "_colorBlendingMaskTexture",
                    "mask_source": str(mask_p),
                    "diffuse_source": str(diff_g),
                    "normal_source": str(norm_g),
                    "material_source": str(mat_g),
                    "tint": [0.2, 0.9, 0.3, 1.0],
                    "uv_transform": [2.0, 0.0, 0.0, 2.0, 0.0, 0.0],
                    "blend_flags": 15,
                    "blend_opacity": 1.0,
                },
                {
                    "layer_role": "detail",
                    "shader_family": "SkinnedMeshStandard_Ver2",
                    "mask_channel": "b",
                    "mask_parameter": "_colorBlendingMaskTexture",
                    "mask_source": str(mask_p),
                    "diffuse_source": str(diff_b),
                    "normal_source": str(norm_b),
                    "material_source": str(mat_b),
                    "tint": [0.25, 0.4, 0.95, 1.0],
                    "uv_transform": [2.0, 0.0, 0.0, 2.0, 0.0, 0.0],
                    "blend_flags": 15,
                    "blend_opacity": 1.0,
                },
                {
                    "layer_role": "grime",
                    "shader_family": "SkinnedMeshStandard_Ver2",
                    "mask_channel": "r",
                    "mask_parameter": "_colorBlendingMaskTexture",
                    "mask_source": str(mask_p),
                    "detail_mask_source": str(mg_p),
                    "diffuse_source": str(grime_d),
                    "material_source": str(grime_m),
                    "tint": [0.2, 0.15, 0.1, 1.0],
                    "uv_transform": [1.0, 0.0, 0.0, 1.0, 0.0, 0.0],
                    "grime_blend": [64, 192, 128],
                },
            ],
        },
    }

    baked = bake_preview_core_material(source, cache_dir=tmp_path / "cache_multi")
    rgb = np.asarray(Image.open(baked["base_path"]).convert("RGB"), dtype=np.float32)
    orm = np.asarray(Image.open(baked["metallic_roughness_path"]).convert("RGB"), dtype=np.float32)
    nrm = np.asarray(Image.open(baked["normal_path"]).convert("RGB"), dtype=np.float32)

    # Color per region (clean R, G, B) + grime darkening on top-left R
    r_clean = rgb[20, 20]
    g_clean = rgb[16, 48]
    b_clean = rgb[48, 32]
    r_grime = rgb[2, 2]
    assert r_clean[0] > r_clean[1] + 50 and r_clean[0] > r_clean[2] + 50
    assert g_clean[1] > g_clean[0] + 50 and g_clean[1] > g_clean[2] + 50
    assert b_clean[2] > b_clean[0] + 50 and b_clean[2] > b_clean[1] + 50
    assert r_grime.mean() < r_clean.mean() - 40

    # Normal tilt per region
    assert nrm[20, 20, 0] > 170
    assert nrm[16, 48, 0] < 90
    assert nrm[48, 32, 1] > 170

    # ORM roughness (G) and metalness (B) per region + grime matte override
    assert orm[20, 20, 1] < 70 and orm[20, 20, 2] > 200
    assert orm[16, 48, 1] > 170 and orm[16, 48, 2] < 60
    assert 95 < orm[48, 32, 1] < 145 and 105 < orm[48, 32, 2] < 155
    assert orm[2, 2, 1] > orm[20, 20, 1] + 120 and orm[2, 2, 2] < 40


def test_opaque_bake_writes_rgb_pngs_and_preserves_transparent_base_alpha(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg_rgb"
    mask = _write_png(pkg / "mask.png", (255, 0, 0, 255), size=(16, 16))
    det = _write_png(pkg / "det.png", (180, 120, 90, 255), size=(16, 16))
    det_n = _write_png(pkg / "det_n.png", (160, 128, 255, 255), size=(16, 16))
    det_m = _write_png(pkg / "det_m.png", (255, 110, 200, 255), size=(16, 16))
    opaque_base = _write_png(pkg / "base_opaque.png", (200, 200, 200, 255), size=(16, 16))

    alpha_arr = np.full((16, 16, 4), (200, 200, 200, 255), dtype=np.uint8)
    alpha_arr[:8, :8, 3] = 90
    cutout_base = _write_png(pkg / "base_cutout.png", alpha_arr)

    def _src(base_path: Path) -> dict:
        return {
            "package": str(pkg / "manifest.json"),
            "batch": {
                "shader_family": "SkinnedMeshStandard_Ver2",
                "material_layers": [
                    {"layer_role": "base", "shader_family": "SkinnedMeshStandard_Ver2", "diffuse_source": str(base_path)},
                    {
                        "layer_role": "detail",
                        "shader_family": "SkinnedMeshStandard_Ver2",
                        "mask_channel": "r",
                        "mask_parameter": "_colorBlendingMaskTexture",
                        "mask_source": str(mask),
                        "diffuse_source": str(det),
                        "normal_source": str(det_n),
                        "material_source": str(det_m),
                        "blend_flags": 15,
                        "blend_opacity": 1.0,
                    },
                ],
            },
        }

    opaque_baked = bake_preview_core_material(_src(opaque_base), cache_dir=tmp_path / "cache_opaque")
    for key in ("base_path", "metallic_roughness_path", "normal_path"):
        with Image.open(opaque_baked[key]) as img:
            assert img.mode == "RGB", key

    cutout_baked = bake_preview_core_material(_src(cutout_base), cache_dir=tmp_path / "cache_cutout")
    with Image.open(cutout_baked["base_path"]) as img:
        assert img.mode == "RGBA"
        px = np.asarray(img)
        assert int(px[:8, :8, 3].mean()) < 120
        assert int(px[8:, 8:, 3].min()) == 255
    for key in ("metallic_roughness_path", "normal_path"):
        with Image.open(cutout_baked[key]) as img:
            assert img.mode == "RGB", key


def test_tiled_sampling_cv2_matches_numpy_reference() -> None:
    from cdmw.modding.material_layer_bake import (
        _sample_tiled_masked_rgba_np,
        _sample_tiled_rgba_np,
        _sample_uv_grid_np,
    )

    rng = np.random.default_rng(42)
    out_w, out_h = 128, 96
    xform = [3.2, -0.45, 0.35, 2.7, 0.17, -0.29]
    a0, a1, a2, a3, tx, ty = xform
    ux = (np.arange(out_w, dtype=np.float32) + 0.5) / float(out_w)
    vy = (np.arange(out_h, dtype=np.float32) + 0.5) / float(out_h)
    lu = (a0 * ux[None, :] + a2 * vy[:, None] + tx) % 1.0
    lv = (a1 * ux[None, :] + a3 * vy[:, None] + ty) % 1.0

    for channels in (2, 3, 4):
        src = rng.uniform(0.0, 1.0, (32, 32, channels)).astype(np.float32)
        ref = _sample_uv_grid_np(np, src, out_w, out_h, lu, lv)
        got = _sample_tiled_rgba_np(np, src, out_w, out_h, xform)
        assert got.shape == ref.shape
        diff = np.abs(got - ref)
        assert float(diff.max()) < 0.025
        assert float(diff.mean()) < 0.004

        ys, xs = np.nonzero(np.ones((out_h, out_w), dtype=bool))
        got_masked = _sample_tiled_masked_rgba_np(np, src, out_w, out_h, xform, ys, xs)
        assert float(np.abs(got_masked - ref[ys, xs]).max()) < 0.025


def test_glb_pixel_budget_scales_multi_material_bakes_and_skips_orm_splits(tmp_path: Path) -> None:
    from cdmw.modding.material_layer_bake import (
        prebake_preview_core_materials,
        resolve_glb_layer_bake_max_size,
    )
    from cdmw.modding.mesh_glb_interchange import export_glb
    from cdmw.modding.mesh_parser import ParsedMesh, SubMesh

    pkg = tmp_path / "pkg_budget"
    mask = _write_png(pkg / "mask.png", (255, 0, 0, 255), size=(32, 32))
    det = _write_png(pkg / "det_512.png", (180, 120, 90, 255), size=(512, 512))
    det_n = _write_png(pkg / "det_n.png", (160, 128, 255, 255), size=(64, 64))
    det_m = _write_png(pkg / "det_m.png", (255, 110, 200, 255), size=(64, 64))

    def _make_sub(idx: int) -> SubMesh:
        sub = SubMesh(
            name=f"Part_{idx}",
            material=f"Mat_{idx}",
            vertices=[(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)],
            normals=[(0.0, 0.0, 1.0)] * 3,
            uvs=[(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)],
            faces=[(0, 1, 2)],
        )
        sub.preview_native_material_overrides = {
            "preview_core_material_source": {
                "package": str(pkg / f"m{idx}.json"),
                "batch": {
                    "shader_family": "SkinnedMeshStandard_Ver2",
                    "material_layers": [
                        {"layer_role": "base", "shader_family": "SkinnedMeshStandard_Ver2"},
                        {
                            "layer_role": "detail",
                            "shader_family": "SkinnedMeshStandard_Ver2",
                            "mask_channel": "r",
                            "mask_parameter": "_colorBlendingMaskTexture",
                            "mask_source": str(mask),
                            "diffuse_source": str(det),
                            "normal_source": str(det_n),
                            "material_source": str(det_m),
                            "tint": [0.9, 0.1 + 0.02 * idx, 0.2, 1.0],
                            "uv_transform": [8.0, 0.0, 0.0, 8.0, 0.0, 0.0],
                            "blend_flags": 15,
                            "blend_opacity": 1.0,
                        },
                    ],
                },
            }
        }
        return sub

    assert resolve_glb_layer_bake_max_size([_make_sub(i) for i in range(4)]) == 4096
    assert resolve_glb_layer_bake_max_size([_make_sub(i) for i in range(14)]) == 2048
    assert resolve_glb_layer_bake_max_size([_make_sub(i) for i in range(20)]) == 1024

    subs_small = [_make_sub(i) for i in range(3)]
    prebaked = prebake_preview_core_materials(subs_small, max_size=64)
    assert set(prebaked.keys()) == {0, 1, 2}

    mesh = ParsedMesh(path=str(pkg / "armor.pac"), format="pac", submeshes=subs_small)
    files = export_glb(mesh, tmp_path / "glb_out", "armor", bake_max_size=64)
    assert not any(str(f).endswith(("-G.png", "-B.png")) for f in files)
    with Image.open(prebaked[0]["base_path"]) as img:
        assert img.size == (64, 64)
