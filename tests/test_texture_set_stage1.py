"""Tests for Stage 1 isolated PBR Texture-Set model, UV wireframe, and seam dilation."""

from __future__ import annotations

import numpy as np

from cdmw.domain.textures.texture_set import (
    SUPPORTED_BLEND_MODES,
    TextureSetLayer,
    composite_texture_set,
    pack_texture_set_to_maps,
    unpack_packed_maps_to_texture_set,
)
from cdmw.domain.textures.uv_wireframe_and_dilation import (
    dilate_uv_seams,
    rasterize_uv_coverage_mask,
    rasterize_uv_wireframe,
)


def test_material_texture_unpack_edit_repack_preserves_r_and_a_byte_exact() -> None:
    rng = np.random.default_rng(42)
    material = rng.integers(0, 256, size=(16, 16, 4), dtype=np.uint8)
    doc = unpack_packed_maps_to_texture_set(16, 16, {"material": material})

    # Untouched round-trip is completely byte-exact.
    untouched = pack_texture_set_to_maps(doc, composite_texture_set(doc))
    assert np.array_equal(untouched["material"], material)

    # Edit roughness + metalness via a multi-channel Fill layer.
    doc.layers.append(
        TextureSetLayer(
            layer_id="polish",
            name="Polish",
            kind="fill",
            enabled_channels=frozenset({"roughness", "metalness"}),
            fill_values={"roughness": (0.25,), "metalness": (0.85,)},
        )
    )
    packed = pack_texture_set_to_maps(doc, composite_texture_set(doc))
    out_mat = packed["material"]
    assert np.array_equal(out_mat[..., 0], material[..., 0])
    assert np.array_equal(out_mat[..., 3], material[..., 3])
    assert int(out_mat[0, 0, 1]) == 64
    assert int(out_mat[0, 0, 2]) == 217


def test_two_channel_normal_unpack_and_reoriented_normal_blend() -> None:
    # Base slope tilted +X: nx=0.6, ny=0.0 => nz=0.8. Stored in RG with B=0 (BC5 style).
    nx_u8 = round((0.6 * 0.5 + 0.5) * 255)
    ny_u8 = 128
    base_normal = np.zeros((4, 4, 4), dtype=np.uint8)
    base_normal[..., 0] = nx_u8
    base_normal[..., 1] = ny_u8
    base_normal[..., 2] = 0
    base_normal[..., 3] = 255

    doc = unpack_packed_maps_to_texture_set(4, 4, {"normal": base_normal}, two_channel_normal=True)
    # Reconstructed Z should be ~0.8 -> ~230 in [0..255].
    unpacked_comp = composite_texture_set(doc)["normal"]
    assert abs(int(unpacked_comp[0, 0, 2]) - round((0.8 * 0.5 + 0.5) * 255)) <= 1

    # Add detail normal also tilted +X (0.6, 0, 0.8) with RNM blend => ~37deg + 37deg => (0.96, 0, 0.28).
    detail = np.zeros((4, 4, 4), dtype=np.uint8)
    detail[..., 0] = round((0.6 * 0.5 + 0.5) * 255)
    detail[..., 1] = 128
    detail[..., 2] = round((0.8 * 0.5 + 0.5) * 255)
    detail[..., 3] = 255
    doc.layers.append(
        TextureSetLayer(
            layer_id="detail_n",
            name="Detail Normal",
            kind="paint",
            enabled_channels=frozenset({"normal"}),
            channel_blend_modes={"normal": "reoriented_normal"},
            channel_pixels={"normal": detail},
        )
    )
    blended = composite_texture_set(doc)["normal"]
    n_vec = (blended[0, 0, :3].astype(np.float32) / 255.0) * 2.0 - 1.0
    assert abs(float(np.linalg.norm(n_vec)) - 1.0) < 0.02
    assert abs(float(n_vec[0]) - 0.96) < 0.03
    assert abs(float(n_vec[2]) - 0.28) < 0.03


def test_multichannel_fill_paint_and_masks_simultaneously() -> None:
    albedo = np.full((8, 8, 4), (40, 40, 40, 255), dtype=np.uint8)
    material = np.full((8, 8, 4), (200, 204, 0, 255), dtype=np.uint8)  # rough=0.8, metal=0
    doc = unpack_packed_maps_to_texture_set(8, 8, {"albedo": albedo, "material": material})

    mask = np.zeros((8, 8), dtype=np.uint8)
    mask[:, 4:] = 255  # right half active

    doc.layers.append(
        TextureSetLayer(
            layer_id="gold_wear",
            name="Gold Edge",
            kind="fill",
            enabled_channels=frozenset({"base_color", "roughness", "metalness"}),
            fill_values={
                "base_color": (1.0, 0.8, 0.2, 1.0),
                "roughness": (0.2,),
                "metalness": (1.0,),
            },
            mask=mask,
        )
    )
    paint_rgba = np.zeros((8, 8, 4), dtype=np.uint8)
    paint_rgba[0:2, 0:2] = (10, 200, 30, 255)
    doc.layers.append(
        TextureSetLayer(
            layer_id="moss",
            name="Moss Paint",
            kind="paint",
            enabled_channels=frozenset({"base_color", "roughness"}),
            channel_pixels={
                "base_color": paint_rgba,
                "roughness": np.dstack([np.full((8, 8), 255, dtype=np.uint8), paint_rgba[..., 3]]),
            },
        )
    )

    comp = composite_texture_set(doc)
    # Left bottom remains untouched base.
    assert tuple(comp["base_color"][6, 1]) == (40, 40, 40, 255)
    assert int(comp["roughness"][6, 1]) == 204
    assert int(comp["metalness"][6, 1]) == 0
    # Right half gets gold fill across all three channels.
    assert tuple(comp["base_color"][6, 6]) == (255, 204, 51, 255)
    assert int(comp["roughness"][6, 6]) == 51
    assert int(comp["metalness"][6, 6]) == 255
    # Top-left gets moss paint on base_color + roughness.
    assert tuple(comp["base_color"][0, 0]) == (10, 200, 30, 255)
    assert int(comp["roughness"][0, 0]) == 255

    # Inverting the gold mask swaps left/right coverage.
    doc.layers[0].mask_inverted = True
    comp_inv = composite_texture_set(doc)
    assert tuple(comp_inv["base_color"][6, 6]) == (40, 40, 40, 255)
    assert tuple(comp_inv["base_color"][6, 1]) == (255, 204, 51, 255)


def test_all_14_blend_modes_and_transparent_hidden_rgb_preservation() -> None:
    assert len(SUPPORTED_BLEND_MODES) == 14
    # 2x2 albedo with hidden RGB under alpha=0 in pixel (0,0) and opaque (0.5, 0.5, 0.5) in (0,1).
    albedo = np.zeros((2, 2, 4), dtype=np.uint8)
    albedo[0, 0] = (123, 45, 67, 0)
    albedo[0, 1] = (128, 128, 128, 255)
    albedo[1, 0] = (64, 192, 128, 255)
    albedo[1, 1] = (200, 100, 50, 255)

    for mode in SUPPORTED_BLEND_MODES:
        doc = unpack_packed_maps_to_texture_set(2, 2, {"albedo": albedo})
        overlay = np.zeros((2, 2, 4), dtype=np.uint8)
        # Leave pixel (0,0) transparent so hidden RGB must remain intact!
        overlay[0, 1] = (128, 64, 255, 255)
        overlay[1, 0] = (128, 128, 255, 255)
        overlay[1, 1] = (128, 128, 255, 0)  # transparent overlay over opaque backdrop
        doc.layers.append(
            TextureSetLayer(
                layer_id=f"blend_{mode}",
                name=mode,
                kind="paint",
                enabled_channels=frozenset({"base_color"}),
                channel_blend_modes={"base_color": mode},
                channel_pixels={"base_color": overlay},
            )
        )
        comp = composite_texture_set(doc)["base_color"]
        assert tuple(comp[0, 0]) == (123, 45, 67, 0)
        assert tuple(comp[1, 1]) == (200, 100, 50, 255)

    # Check specific expected results on (0,1) for key blend modes.
    def eval_mode(mode_name: str) -> tuple[int, int, int, int]:
        doc = unpack_packed_maps_to_texture_set(2, 2, {"albedo": albedo})
        ov = np.full((2, 2, 4), (128, 64, 200, 255), dtype=np.uint8)
        ov[0, 0, 3] = 0
        doc.layers.append(
            TextureSetLayer(
                layer_id="m",
                name=mode_name,
                kind="paint",
                enabled_channels=frozenset({"base_color"}),
                channel_blend_modes={"base_color": mode_name},
                channel_pixels={"base_color": ov},
            )
        )
        return tuple(int(v) for v in composite_texture_set(doc)["base_color"][0, 1])

    assert eval_mode("multiply")[0] == 64  # ~0.5 * 0.5
    assert eval_mode("darken") == (128, 64, 128, 255)
    assert eval_mode("lighten") == (128, 128, 200, 255)
    assert eval_mode("linear_dodge")[2] == 255


def test_uv_wireframe_coverage_and_seam_dilation_eliminates_mip_darkening() -> None:
    # Single quad covering UV [0.28..0.72] x [0.28..0.72] (cuts across 2x2 mip blocks).
    uvs = np.array(
        [
            [0.28, 0.28],
            [0.72, 0.28],
            [0.72, 0.72],
            [0.28, 0.72],
        ],
        dtype=np.float32,
    )
    indices = np.array([0, 1, 2, 0, 2, 3], dtype=np.int32)
    mask = rasterize_uv_coverage_mask(32, 32, uvs, indices)
    assert bool(mask[16, 16]) is True
    assert bool(mask[8, 16]) is False
    assert bool(mask[9, 16]) is True
    assert bool(mask[0, 0]) is False
    assert bool(mask[31, 31]) is False

    wire = rasterize_uv_wireframe(32, 32, uvs, indices, color=(255, 255, 255, 255))
    assert tuple(wire[8, 16]) == (255, 255, 255, 255)
    assert tuple(wire[16, 16]) == (255, 255, 255, 255)  # Diagonal edge passes through center
    assert tuple(wire[11, 20]) == (0, 0, 0, 0)  # Off-diagonal interior stays empty

    # Paint solid bright orange (240, 120, 40, 255) inside UV island, black (0, 0, 0, 255) in gutters.
    img = np.zeros((32, 32, 4), dtype=np.uint8)
    img[..., 3] = 255
    img[mask] = (240, 120, 40, 255)

    # Without dilation, a 2x box downsample mixes black gutter into boundary mip texels.
    undilated_mip1 = img.reshape(16, 2, 16, 2, 4).mean(axis=(1, 3))
    dilated = dilate_uv_seams(img, mask, radius=4, preserve_alpha=False)
    assert np.array_equal(dilated[mask], img[mask])  # Covered island stays byte-exact!

    dilated_mip1 = dilated.reshape(16, 2, 16, 2, 4).mean(axis=(1, 3))
    # Any mip1 texel touching covered quad retains exact orange color with zero black bleed.
    covered_mip1 = mask.reshape(16, 2, 16, 2).any(axis=(1, 3))
    assert np.allclose(dilated_mip1[covered_mip1][..., :3], [240.0, 120.0, 40.0])
    assert float(undilated_mip1[covered_mip1][..., 0].min()) < 240.0

    # With preserve_alpha=True on alpha=0 gutter, RGB bleeds outward while alpha=0 stays untouched.
    alpha_gutter = np.zeros((32, 32, 4), dtype=np.uint8)
    alpha_gutter[mask] = (240, 120, 40, 255)
    dilated_keep_a = dilate_uv_seams(alpha_gutter, mask, radius=2, preserve_alpha=True)
    assert int(dilated_keep_a[8, 16, 0]) == 240
    assert int(dilated_keep_a[8, 16, 3]) == 0
