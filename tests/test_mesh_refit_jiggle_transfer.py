"""Morph & Refit experimental body-jiggle transfer: rules, PAC lanes and history."""

from __future__ import annotations

import struct
from types import SimpleNamespace

import pytest

from cdmw.domain.mesh.jiggle_transfer import (
    JiggleTransferSettings, blend_skin_row, distance_falloff, is_jiggle_helper_bone, jiggle_numerator,
    quantize_weights, target_numerator, with_numerator,
)
from cdmw.modding.mesh_parser import _decode_pac_skin_influences
from cdmw.modding.pac_cloth import decode_pac_cloth_binding, pac_cloth_lods
from cdmw.modding.pac_jiggle_transfer import BodySurface, transfer_body_jiggle
from cdmw.services.mesh_service_morph_jiggle import (
    JiggleTransferHistory, draft_jiggle_record, jiggle_history_from_draft, rigid_exclusions,
)
from tests.test_mesh_pac_topology_serializer import _pac_fixture

BODY_NAMES = ("", "", "", "Bip01 L Chest_sub", "", "", "", "Bip01 Spine2")
GARMENT_NAMES = ("", "", "", "Bip01 Spine2", "", "", "", "Bip01 L Chest_sub")


def _fixture(*, jiggle_low: int, z: int = 0, cloth: bool = False) -> bytes:
    data = bytearray(_pac_fixture(skinned=True))
    for level in pac_cloth_lods(bytes(data)):
        for part in level.submeshes:
            for index, offset in enumerate(part.source_vertex_offsets):
                data[offset + 38] = (data[offset + 38] & 0xF0) | jiggle_low
                struct.pack_into("<H", data, offset + 4, z)
                if cloth and index:
                    struct.pack_into("<2e", data, offset + 12, 102.0, 103.0)
                    group = struct.unpack_from("<I", data, offset + 24)[0]
                    struct.pack_into("<I", data, offset + 24, (group & 0x3FF) | 100 << 10 | 101 << 20 | 0xC0000000)
                    data[offset + 32:offset + 36] = bytes((104, 82, 42, 27))
                    data[offset + 39] = 0xC0
    return bytes(data)


def _surface():
    return BodySurface(_fixture(jiggle_low=0), BODY_NAMES)


def _record_lanes(data, offset):
    return bytes(data[offset:offset + 20]), bytes(data[offset + 36:offset + 38]), data[offset + 38] & 0xF0, data[offset + 39]


# -- domain rules ---------------------------------------------------------------------------------


def test_numerator_round_trip_keeps_high_bits():
    assert jiggle_numerator(0x5F) == 0 and jiggle_numerator(0x50) == 15
    assert with_numerator(0xA7, 15) == 0xA0 and with_numerator(0xA7, 0) == 0xAF


def test_target_never_lowers_and_reaches_body_at_full_amount():
    assert target_numerator(10, 4, 1.0) == 10
    assert target_numerator(0, 15, 1.0) == 15
    assert target_numerator(0, 15, 0.5) == 8
    assert target_numerator(3, 15, 0.0) == 3


def test_falloff_is_one_on_surface_and_zero_at_cutoff():
    assert distance_falloff(0.0, 0.03) == 1.0
    assert distance_falloff(0.03, 0.03) == 0.0
    assert 0.0 < distance_falloff(0.015, 0.03) < 1.0


def test_blend_respects_capacity_and_normalises():
    slots, weights = blend_skin_row((1, 2, 3, 4), (0.4, 0.3, 0.2, 0.1), {9: 0.5}, 4)
    assert len(slots) == 4 and 9 in slots and abs(sum(weights) - 1) < 1e-9
    assert blend_skin_row((1,), (1.0,), {}, 6) == ((1,), (1.0,))
    with pytest.raises(ValueError):
        blend_skin_row((1,), (1.0,), {2: 1.5}, 6)


def test_quantize_sums_to_255():
    assert sum(quantize_weights((0.333, 0.333, 0.334))) == 255
    assert quantize_weights((1.0,)) == (255,)


def test_helper_bone_names():
    assert is_jiggle_helper_bone("Bip01 L Chest_sub")
    assert is_jiggle_helper_bone("Bip01 Pelvis_Sub")
    assert is_jiggle_helper_bone("Bip01 L Clavicle_Body sub")
    assert not is_jiggle_helper_bone("Bip01 L Chest")
    assert not is_jiggle_helper_bone("Bip01 Spine2")


def test_settings_validate_and_round_trip():
    settings = JiggleTransferSettings(0.6, 0.02, "selected", ("target",), False, True)
    assert JiggleTransferSettings.from_dict(settings.to_dict()) == settings
    with pytest.raises(ValueError):
        JiggleTransferSettings(strength=1.5)
    with pytest.raises(ValueError):
        JiggleTransferSettings(max_distance=0)
    with pytest.raises(ValueError):
        JiggleTransferSettings(region="selected")
    with pytest.raises(ValueError):
        JiggleTransferSettings.from_dict({**settings.to_dict(), "version": 2})
    with pytest.raises(ValueError):
        JiggleTransferSettings.from_dict({**settings.to_dict(), "unknown": 1})


# -- PAC lanes ------------------------------------------------------------------------------------


def test_transfer_raises_jiggle_at_every_lod_and_touches_only_its_lanes():
    garment = _fixture(jiggle_low=15, z=655)  # about 2 cm off the body
    result, report = transfer_body_jiggle(garment, _surface(), GARMENT_NAMES, JiggleTransferSettings())
    levels = pac_cloth_lods(garment)
    assert {row.lod for row in report.parts if row.raised} == set(range(len(levels)))
    for level in levels:
        for part in level.submeshes:
            for offset in part.source_vertex_offsets:
                assert jiggle_numerator(result[offset + 38]) > 0
                assert _record_lanes(result, offset) == _record_lanes(garment, offset)
    # The helper weight joined LOD 0's first row through the garment's own slot 7.
    offset = levels[0].submeshes[0].source_vertex_offsets[0]
    slots, weights = _decode_pac_skin_influences(result, offset)
    assert 7 in slots and abs(sum(weights) - 1) < 1e-6
    assert report.reweighted > 0 and not report.missing_palette_bones


def test_strength_zero_and_cutoff_leave_the_garment_unchanged():
    garment = _fixture(jiggle_low=15, z=655)
    unchanged, _ = transfer_body_jiggle(garment, _surface(), GARMENT_NAMES, JiggleTransferSettings(strength=0.0))
    assert unchanged == garment
    far = _fixture(jiggle_low=15, z=6553)  # about 20 cm away
    result, report = transfer_body_jiggle(far, _surface(), GARMENT_NAMES, JiggleTransferSettings(max_distance=0.03))
    assert result == far
    assert sum(row.beyond_cutoff for row in report.parts) == sum(row.vertices for row in report.parts)


def test_rigid_parts_and_islands_are_protected_at_every_lod():
    garment = _fixture(jiggle_low=15, z=655)
    result, report = transfer_body_jiggle(garment, _surface(), GARMENT_NAMES, JiggleTransferSettings(),
                                          rigid_parts=frozenset({0}))
    assert result == garment and all(row.rigid == row.vertices for row in report.parts)
    result, _ = transfer_body_jiggle(garment, _surface(), GARMENT_NAMES, JiggleTransferSettings(),
                                     rigid_vertices={0: frozenset({0})})
    lod0 = pac_cloth_lods(garment)[0].submeshes[0].source_vertex_offsets
    assert result[lod0[0] + 38] == garment[lod0[0] + 38]
    assert result[lod0[3] + 38] != garment[lod0[3] + 38]
    # Lower LODs map to their nearest LOD 0 vertex, which is vertex 0 here.
    for level in pac_cloth_lods(garment)[1:]:
        for offset in level.submeshes[0].source_vertex_offsets:
            assert result[offset + 38] == garment[offset + 38]
    # Turning protection off moves them too.
    loose, _ = transfer_body_jiggle(garment, _surface(), GARMENT_NAMES, JiggleTransferSettings(exclude_rigid=False),
                                    rigid_parts=frozenset({0}))
    assert loose != garment


def test_region_filter_splits_by_height_and_part():
    garment = _fixture(jiggle_low=15, z=655)
    upper, _ = transfer_body_jiggle(garment, _surface(), GARMENT_NAMES, JiggleTransferSettings(region="upper"),
                                    split_y=0.5)
    lod0 = pac_cloth_lods(garment)[0].submeshes[0]
    for (x, y, z), offset in zip(lod0.vertices, lod0.source_vertex_offsets):
        assert (upper[offset + 38] != garment[offset + 38]) == (y >= 0.5)
    none, _ = transfer_body_jiggle(garment, _surface(), GARMENT_NAMES,
                                   JiggleTransferSettings(region="selected", selected_parts=("other",)))
    assert none == garment


def test_missing_palette_bones_are_reported_not_added():
    garment = _fixture(jiggle_low=15, z=655)
    names = ("", "", "", "Bip01 Spine2", "", "", "", "Bip01 Spine1")
    result, report = transfer_body_jiggle(garment, _surface(), names, JiggleTransferSettings())
    assert report.missing_palette_bones and "Bip01 L Chest_sub" in report.summary()
    offset = pac_cloth_lods(garment)[0].submeshes[0].source_vertex_offsets[0]
    assert _decode_pac_skin_influences(result, offset) == _decode_pac_skin_influences(garment, offset)


def test_cloth_records_keep_guides_and_four_influences():
    garment = _fixture(jiggle_low=15, z=655, cloth=True)
    result, _ = transfer_body_jiggle(garment, _surface(), GARMENT_NAMES, JiggleTransferSettings())
    for level in pac_cloth_lods(garment):
        for index, offset in enumerate(level.submeshes[0].source_vertex_offsets):
            if not index:
                continue
            assert decode_pac_cloth_binding(result, offset)[1:] == decode_pac_cloth_binding(garment, offset)[1:]
            assert result[offset + 12:offset + 16] == garment[offset + 12:offset + 16]
            assert result[offset + 32:offset + 36] == garment[offset + 32:offset + 36]
            assert len(_decode_pac_skin_influences(result, offset)[0]) <= 4


def test_a_body_without_jiggle_is_refused():
    with pytest.raises(ValueError, match="no jiggle"):
        BodySurface(_fixture(jiggle_low=15), BODY_NAMES)


# -- history and drafts ---------------------------------------------------------------------------


def test_history_undo_redo_restore():
    history = JiggleTransferHistory()
    first, second = JiggleTransferSettings(0.5), JiggleTransferSettings(1.0)
    history.apply(first)
    history.apply(second)
    assert history.undo() == first and history.redo() == second
    history.restore()
    assert history.current is None and history.undo() == second


def test_draft_record_is_optional_and_versioned():
    assert jiggle_history_from_draft({}).current is None
    history = JiggleTransferHistory()
    assert "jiggle_transfer" not in draft_jiggle_record({"format": "x"}, history)
    history.apply(JiggleTransferSettings(0.4))
    record = draft_jiggle_record({"format": "x"}, history)
    reopened = jiggle_history_from_draft(record)
    assert reopened.current == JiggleTransferSettings(0.4) and not reopened.can_undo


def test_rigid_exclusions_map_session_parts_to_asset_parts():
    island = SimpleNamespace(mode="rigid_component", face_indices=(1,))
    settings = (SimpleNamespace(submesh_index=5, mode="rigid_component", island_settings=()),
                SimpleNamespace(submesh_index=6, mode="surface", island_settings=(island,)))
    state = SimpleNamespace(refit=SimpleNamespace(garment_settings=settings))
    mesh = SimpleNamespace(submeshes=[SimpleNamespace(faces=())] * 6 + [SimpleNamespace(faces=[(0, 1, 2), (1, 3, 2)])])
    parts, vertices = rigid_exclusions((5, 6), state, mesh)
    assert parts == frozenset({0}) and vertices == {1: frozenset({1, 2, 3})}


# -- review fixes: blend semantics and body placement ----------------------------------------------


def test_blend_raises_towards_the_body_share_and_never_above():
    # A row already at the body's share is unchanged; a lower one rises to it.
    assert blend_skin_row((1, 9), (0.7, 0.3), {9: 0.3}, 6) == ((1, 9), (0.7, 0.3))
    assert blend_skin_row((1, 9), (0.7, 0.3), {9: 0.2}, 6) == ((1, 9), (0.7, 0.3))
    slots, weights = blend_skin_row((1, 9), (0.9, 0.1), {9: 0.4}, 6)
    assert dict(zip(slots, weights)) == pytest.approx({1: 0.6, 9: 0.4})


def test_self_transfer_is_a_no_op_within_quantisation():
    body = _fixture(jiggle_low=0)
    result, report = transfer_body_jiggle(body, BodySurface(body, BODY_NAMES), BODY_NAMES, JiggleTransferSettings())
    assert result == body and report.raised == 0 and report.reweighted == 0


def _shifted(data: bytes, dz: int) -> bytes:
    out = bytearray(data)
    for level in pac_cloth_lods(data):
        for part in level.submeshes:
            for offset in part.source_vertex_offsets:
                z = struct.unpack_from("<H", out, offset + 4)[0]
                struct.pack_into("<H", out, offset + 4, z + dz)
    return bytes(out)


def test_a_morphed_body_is_measured_where_it_is_now():
    body = _fixture(jiggle_low=0)
    garment = _fixture(jiggle_low=15, z=6553 + 655)   # 2 cm from the moved body, 22 cm from the original
    stale = BodySurface(body, BODY_NAMES)
    unchanged, _ = transfer_body_jiggle(garment, stale, GARMENT_NAMES, JiggleTransferSettings())
    assert unchanged == garment
    current = BodySurface(body, BODY_NAMES, current_data=_shifted(body, 6553))
    moved, report = transfer_body_jiggle(garment, current, GARMENT_NAMES, JiggleTransferSettings())
    assert report.raised > 0 and moved != garment


class _Shift:
    """A neutral appearance that moves every vertex along z."""

    def __init__(self, dz):
        self.dz = dz

    def to_neutral(self, mesh):
        import copy

        shown = copy.deepcopy(mesh)
        for part in shown.submeshes:
            part.vertices = [(x, y, z + self.dz) for x, y, z in part.vertices]
        return shown


def test_body_and_garment_meet_in_neutral_space():
    body = _fixture(jiggle_low=0)
    garment = _fixture(jiggle_low=15, z=6553)          # 20 cm away in its own source space
    surface = BodySurface(body, BODY_NAMES, appearance=_Shift(0.0))
    apart, _ = transfer_body_jiggle(garment, surface, GARMENT_NAMES, JiggleTransferSettings())
    assert apart == garment
    together, report = transfer_body_jiggle(garment, surface, GARMENT_NAMES, JiggleTransferSettings(),
                                            appearance=_Shift(-6553 / 32767))
    assert report.raised > 0 and together != garment
    # The PAC keeps its own coordinates: only the jiggle and skin lanes changed.
    for level in pac_cloth_lods(garment):
        for offset in level.submeshes[0].source_vertex_offsets:
            assert _record_lanes(together, offset) == _record_lanes(garment, offset)
