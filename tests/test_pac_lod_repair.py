"""Lower LODs that CDMW broke before 0.12.0-alpha.6 are recognised and rebuilt; other LODs are left alone."""

import struct

import pytest

from cdmw.modding.mesh_importer import build_mesh
from cdmw.modding.mesh_parser import parse_pac
from cdmw.modding.pac_cloth import pac_cloth_lods
from cdmw.modding.pac_lod_repair import (
    _layout, broken_pac_lods, pac_lod_counts, repair_edited_pac, repair_pac_lods,
)
from tests.broken_lod_fixtures import broken_pac, grid, intact_pac, old_thinned_lod, write_lods
from tests.test_pac_cloth_guide_builder import guide_free_pac
from tests.test_pac_lod_section_mapping import LAYOUTS, _different_lods


@pytest.mark.parametrize("targets", [(64, 32, 1), (100, 50, 7), (127, 43, 2), (128, 60, 12)])
def test_only_the_broken_part_gets_its_full_model_back(targets):
    source = broken_pac(targets=targets)
    lods = tuple(lod for lod, target in enumerate(targets, 1) if target < 128)
    assert broken_pac_lods(source) == {0: lods}
    before = _layout(source).records
    output, repaired = repair_pac_lods(source)
    after = _layout(output).records
    assert repaired == {0: lods}
    # A LOD that already held every triangle is not rewritten.
    assert after[0] == [before[0][0 if lod in lods else lod] for lod in range(4)] and after[1] == before[1]
    assert not broken_pac_lods(output)
    assert repair_pac_lods(output) == (output, {})
    faces = grid()[1]
    assert all(len(level.submeshes[0].faces) == len(faces) for level in pac_cloth_lods(output))
    # The full model itself is not touched.
    for old, new in zip(parse_pac(source, "a.pac").submeshes, parse_pac(output, "a.pac").submeshes, strict=True):
        assert (old.vertices, old.faces, old.uvs) == (new.vertices, new.faces, new.uvs)


def test_triangles_that_collapsed_were_dropped_after_the_thinning():
    data = intact_pac(parts=1)
    vertices, indices = _layout(data).records[0][0]
    flat = list(struct.unpack(f"<{len(indices) // 2}H", indices))
    flat[6 * 3 + 1] = flat[6 * 3]  # triangle 6 collapses; a step of 2 picks it
    full = (vertices, struct.pack(f"<{len(flat)}H", *flat))
    thin_vertices, thin = old_thinned_lod(*full, 64)
    # As the old writer: a collapsed triangle is skipped before its vertices are numbered.
    numbers, kept = {}, []
    for start in range(0, len(flat), 6):
        face = flat[start:start + 3]
        if len(set(face)) == 3:
            kept += [numbers.setdefault(index, len(numbers)) for index in face]
    thin = struct.pack(f"<{len(kept)}H", *kept)
    thin_vertices = b"".join(vertices[index * 40:index * 40 + 40] for index in numbers)
    assert len(kept) == 63 * 3
    source = write_lods(data, {0: [full, (thin_vertices, thin), full, full]})
    assert broken_pac_lods(source) == {0: (1,)}


def test_a_reshaped_part_keeps_its_breakage_and_is_still_recognised():
    source = broken_pac()
    edited = parse_pac(source, "a.pac")
    edited.submeshes[0].vertices = [(x * 1.5 + 0.2, y, z + x * y) for x, y, z in edited.submeshes[0].vertices]
    output = build_mesh(edited, source)
    assert broken_pac_lods(output) == {0: (1, 2, 3)}
    rebuilt, repaired = repair_edited_pac(source, output)
    assert repaired == {0: (1, 2, 3)}
    levels = pac_cloth_lods(rebuilt)
    assert all(level.submeshes[0].vertices == levels[0].submeshes[0].vertices for level in levels)
    assert levels[0].submeshes[0].vertices[-1] == pytest.approx((1.7, 1., 1.), abs=.001)


def test_the_opened_file_tells_what_was_broken_when_the_edit_hides_it():
    source = broken_pac()
    layout = _layout(source).records
    vertices, indices = layout[0][0]
    # Direct export folds deleted triangles; the pattern is no longer in the file.
    folded = (vertices, bytes(6 * 9) + indices[6 * 9:])
    edited = write_lods(source, {0: [folded, *layout[0][1:]]})
    assert not broken_pac_lods(edited)
    output, repaired = repair_edited_pac(source, edited)
    assert repaired == {0: (1, 2, 3)} and _layout(output).records[0] == [folded] * 4


def test_lods_the_edit_wrote_itself_are_kept():
    source = broken_pac()
    assert repair_edited_pac(source, intact_pac()) == (intact_pac(), {})


@pytest.mark.parametrize("lod_count,fixed_slots", LAYOUTS)
def test_real_reductions_and_other_layouts_are_not_flagged(lod_count, fixed_slots):
    # One triangle of two is also what the thinning gives, but so few prove nothing.
    source = _different_lods(lod_count, fixed_slots=fixed_slots)
    assert broken_pac_lods(source) == {}
    assert repair_pac_lods(source, {}) == (source, {})
    assert len(pac_lod_counts(source)) == (2 * lod_count if lod_count > 1 else 0)


def test_loose_triangles_with_other_positions_are_not_flagged():
    """Shipped parts whose triangles share no vertices are always numbered 0, 1, 2; that alone proves nothing."""
    points = [(i % 7 / 7, i % 11 / 11, 0.0) for i in range(120)]
    data = guide_free_pac(lods=4, parts=1, shapes={0: (points, [(i, i + 1, i + 2) for i in range(0, 120, 3)])})
    full = _layout(data).records[0][0]
    thin = old_thinned_lod(*full, 20)
    other = bytearray(thin[0])
    for index in range(len(other) // 40):
        struct.pack_into("<3H", other, index * 40, index * 300, 32767 - index * 200, 0)
    source = write_lods(data, {0: [full, (bytes(other), thin[1]), full, full]})
    assert not broken_pac_lods(source)
    assert broken_pac_lods(write_lods(data, {0: [full, thin, full, full]})) == {0: (1,)}


def test_unreadable_files_are_not_flagged_and_say_why():
    source = broken_pac()
    for data in (b"", b"PAR ", b"not a mesh" * 20, source[:300], source[:-40]):
        assert broken_pac_lods(data) == {}
        with pytest.raises(ValueError):
            pac_lod_counts(data)


def test_counts_name_every_part_and_lod():
    rows = pac_lod_counts(broken_pac())
    assert [(row.part, row.lod, row.triangles, row.broken) for row in rows] == [
        (0, 0, 128, False), (0, 1, 64, True), (0, 2, 32, True), (0, 3, 1, True),
        *((1, lod, 128, False) for lod in range(4))]
    assert rows[0].name == "guide0"
