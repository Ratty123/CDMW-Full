"""Exact UV overlap counts: the Python mirror of ``cdmw_bake::uv_gbuffer``.

The fixtures and expected numbers are the ones ``overlap_tests`` in
``tools/rust_mesh_lab/crates/cdmw_bake/src/uv_gbuffer.rs`` asserts, so both sides
report the same overlap for the same layout.
"""

from __future__ import annotations

import numpy as np
import pytest

from cdmw.domain.textures.uv_wireframe_and_dilation import (
    UV_OVERLAP_EMPTY_RGBA,
    UV_OVERLAP_MIRRORED_RGBA,
    UV_OVERLAP_SINGLE_RGBA,
    UV_OVERLAP_STACKED_RGBA,
    blend_uv_overlap_tint,
    compute_uv_overlap,
    uv_overlap_highlight_rgba8,
)

LO = 2.5 / 16.0
HI = 13.5 / 16.0


def _quad(lo, hi, material=0, mirrored=False):
    uvs = [(lo, lo), (hi, lo), (hi, hi), (lo, hi)]
    tris = [(0, 2, 1), (0, 3, 2)] if mirrored else [(0, 1, 2), (0, 2, 3)]
    return uvs, tris, material


def _fan():
    c = 8.5 / 16.0
    uvs = [(c, c), (LO, LO), (HI, LO), (HI, HI), (LO, HI)]
    return uvs, [(0, 1, 2), (0, 2, 3), (0, 3, 4), (0, 4, 1)], 0


def _seam_quad():
    uvs = [(0.75, 0.25), (1.25, 0.25), (1.25, 0.75), (0.75, 0.75)]
    return uvs, [(0, 1, 2), (0, 2, 3)], 0


def _layout(*islands):
    uvs, tris, mats = [], [], []
    for island_uvs, island_tris, material in islands:
        base = len(uvs)
        uvs.extend(island_uvs)
        tris.extend(tuple(base + i for i in tri) for tri in island_tris)
        mats.extend([material] * len(island_tris))
    return np.asarray(uvs, dtype=np.float32), np.asarray(tris, dtype=np.int64), mats


def _overlap(size, *islands):
    uvs, tris, mats = _layout(*islands)
    return compute_uv_overlap(size, size, uvs, tris, materials=mats)


@pytest.mark.parametrize("island", [_quad(LO, HI), _fan(), _seam_quad()], ids=["quad", "fan", "seam"])
def test_triangles_sharing_edges_and_vertices_never_overlap(island):
    result = _overlap(16, island)
    assert result.claimed_texels > 0
    assert result.overlap_texels == 0
    assert result.max_claims == 1
    assert not result.has_overlap


def test_quad_claims_half_open_texel_range():
    assert _overlap(16, _quad(LO, HI)).claimed_texels == 11 * 11


def test_mirrored_island_overlaps_with_both_windings():
    result = _overlap(16, _quad(LO, HI), _quad(LO, HI, mirrored=True))
    assert (result.claimed_texels, result.overlap_texels, result.mirrored_texels) == (121, 121, 121)
    assert result.max_claims == 2
    assert result.overlap_fraction == pytest.approx(1.0)
    assert int(result.counts[5, 5]) == 2
    rgba = uv_overlap_highlight_rgba8(result)
    assert tuple(rgba[5, 5]) == UV_OVERLAP_MIRRORED_RGBA
    assert tuple(rgba[0, 0]) == UV_OVERLAP_EMPTY_RGBA


def test_stacked_island_overlaps_without_mirroring_and_counts_per_material():
    result = _overlap(16, _quad(LO, HI, material=0), _quad(LO, 7.5 / 16.0, material=1))
    assert (result.claimed_texels, result.overlap_texels, result.mirrored_texels) == (121, 25, 0)
    m0, m1 = result.per_material[0], result.per_material[1]
    assert (m0.claimed_texels, m0.overlap_texels) == (121, 25)
    assert (m1.claimed_texels, m1.overlap_texels) == (25, 25)
    assert m1.overlap_fraction == pytest.approx(1.0)
    rgba = uv_overlap_highlight_rgba8(result)
    assert tuple(rgba[3, 3]) == UV_OVERLAP_STACKED_RGBA
    assert tuple(rgba[10, 10]) == UV_OVERLAP_SINGLE_RGBA
    assert int(result.overlap_mask.sum()) == 25


def test_disjoint_islands_report_no_overlap_at_higher_resolution():
    result = _overlap(64, _quad(0.05, 0.45), _quad(0.55, 0.95))
    assert result.claimed_texels > 0
    assert result.overlap_texels == 0


def test_overlap_tint_marks_only_overlapping_texels():
    result = _overlap(16, _quad(LO, HI), _quad(LO, 7.5 / 16.0))
    base = np.full((16, 16, 4), 100, dtype=np.uint8)
    tinted = blend_uv_overlap_tint(base, result)
    changed = np.any(tinted != base, axis=2)
    assert np.array_equal(changed, result.overlap_mask)
    assert np.array_equal(tinted[..., 3], base[..., 3])


def test_materials_must_match_triangle_count():
    uvs, tris, _mats = _layout(_quad(LO, HI))
    with pytest.raises(ValueError):
        compute_uv_overlap(16, 16, uvs, tris, materials=[0])
