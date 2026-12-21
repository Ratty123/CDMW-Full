"""Distance shape transfer keeps PAC slots, faces and rig data independent."""

import hashlib
import struct
import threading

import numpy as np
import pytest

from cdmw.domain.cancellation import RunCancelled
from cdmw.modding.mesh_pac_builder import _pack_pac_normal, build_pac
from cdmw.modding.mesh_parser import parse_pac
from cdmw.modding.pac_cloth import pac_cloth_lods
from cdmw.modding.pac_lod_shape import transfer_pac_lod_positions
from cdmw.services.mesh_lod_output import can_transfer_pac_shape
from tests.test_mesh_rust_authoring_exact_output import _candidate_reference, _open_exact_session, _request
from tests.test_pac_cloth_guide_builder import guide_free_pac
from tests.test_pac_lod_section_mapping import LAYOUTS, _different_lods


def _edit(data, *, x=-.25):
    mesh = parse_pac(data, "shape.pac")
    mesh.submeshes[0].vertices[0] = (x, 0., 0.)
    return build_pac(mesh, data)


@pytest.mark.parametrize("lods,reserved", LAYOUTS)
def test_shape_follows_exact_points_with_shared_bounds_and_protected_records(lods, reserved):
    source = _different_lods(lods, fixed_slots=reserved)
    edited = _edit(source)
    out, changed = transfer_pac_lod_positions(source, edited)
    assert changed == tuple(range(1, lods))
    assert len(out) == len(edited)
    for lod, (before, after) in enumerate(zip(pac_cloth_lods(edited), pac_cloth_lods(out), strict=True)):
        if lod:
            assert before.submeshes[0].vertices[0][0] == pytest.approx(0, abs=.0001)
        assert after.submeshes[0].vertices[0][0] == pytest.approx(-.25, abs=.0001)
        assert before.submeshes[1].vertices == after.submeshes[1].vertices
        for a, b in zip(before.submeshes, after.submeshes, strict=True):
            assert a.faces == b.faces
            for o in a.source_vertex_offsets:
                assert edited[o+6:o+40] == out[o+6:o+40]
    with pytest.raises(ValueError, match="already has edits"):
        transfer_pac_lod_positions(source, out)


def test_local_sculpt_interpolates_displacement_with_stationary_corners():
    raw = bytearray(_different_lods(4))
    for level in pac_cloth_lods(raw)[1:]:
        # Halfway across triangle (0, 1, 2), with weight 1/2 for corner 0.
        struct.pack_into("<HH", raw, level.submeshes[0].source_vertex_offsets[0], 8192, 8192)
    source = bytes(raw)
    output, _ = transfer_pac_lod_positions(source, _edit(source, x=.2))
    for level in pac_cloth_lods(output)[1:]:
        p = level.submeshes[0]
        assert p.vertices[0] == pytest.approx((.35, .25, 0), abs=.0001)
        assert p.vertices[1:] == [(1., 0., 0.), (0., 1., 0.)]


def test_scale_moves_simplified_silhouette_outside_edited_range():
    raw = bytearray(_different_lods(4))
    levels = pac_cloth_lods(raw)
    for level in levels:
        struct.pack_into("<f", raw, level.submeshes[0].source_descriptor_offset + 31, 1.)
    part = levels[0].submeshes[0]
    struct.pack_into("<H", raw, part.source_vertex_offsets[3] + 4, 16384)
    for level in levels[1:]:
        struct.pack_into("<H", raw, level.submeshes[0].source_vertex_offsets[1] + 4, 32767)
    source = bytes(raw)
    mesh = parse_pac(source, "shape.pac")
    mesh.submeshes[0].vertices = [(x, y, z * 1.25) for x, y, z in mesh.submeshes[0].vertices]
    out, _ = transfer_pac_lod_positions(source, build_pac(mesh, source))
    for a, b in zip(pac_cloth_lods(source), pac_cloth_lods(out), strict=True):
        np.testing.assert_allclose(b.submeshes[0].vertices,
                                   np.asarray(a.submeshes[0].vertices) * (1., 1., 1.25), atol=.0001)


def test_disappearing_part_stays_empty_and_noop_is_exact():
    data = guide_free_pac(parts=2, empty_last=True)
    assert transfer_pac_lod_positions(data, data) == (data, ())
    output, changed = transfer_pac_lod_positions(data, _edit(data))
    assert changed == (1, 2)
    assert not pac_cloth_lods(output)[-1].submeshes[0].vertices


def test_blocks_reordered_faces_conflicting_seams_and_cancellation():
    data = _different_lods(4)
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(RunCancelled):
        transfer_pac_lod_positions(data, data, stop_event=cancel)
    part = pac_cloth_lods(data)[0].submeshes[0]
    malformed = bytearray(data)
    struct.pack_into("<3H", malformed, part.source_index_offset, 0, 2, 1)
    with pytest.raises(ValueError, match="triangles"):
        transfer_pac_lod_positions(data, bytes(malformed))
    conflict = bytearray(data)
    struct.pack_into("<3H", conflict, part.source_vertex_offsets[3], 0, 0, 0)
    with pytest.raises(ValueError, match="conflicting shape edits"):
        transfer_pac_lod_positions(bytes(conflict), _edit(bytes(conflict)))


def _hard_edge(normal, uv=None):
    """LOD0 with vertex 3 on top of vertex 0, told apart by ``normal`` or ``uv``; lower levels keep vertex 0."""
    raw = bytearray(_different_lods(4))
    for level in pac_cloth_lods(raw):
        offsets = level.submeshes[0].source_vertex_offsets
        struct.pack_into("<I", raw, offsets[0] + 16, _pack_pac_normal((0., 0., 1.), 0))
        if len(offsets) > 3:
            struct.pack_into("<3H", raw, offsets[3], 0, 0, 0)
            struct.pack_into("<I", raw, offsets[3] + 16, _pack_pac_normal(normal, 0))
            if uv is not None:
                struct.pack_into("<2e", raw, offsets[3] + 8, *uv)
    return bytes(raw)


@pytest.mark.parametrize("side", [0, 3])
@pytest.mark.parametrize("normal,uv", [((1., 0., 0.), None), ((0., 0., 1.), (.75, .75))])
def test_edit_that_opens_a_seam_moves_a_reduced_vertex_with_its_own_side(side, normal, uv):
    source = _hard_edge(normal, uv)
    mesh = parse_pac(source, "shape.pac")
    mesh.submeshes[0].vertices[side] = (-.25, 0., 0.)
    out, _ = transfer_pac_lod_positions(source, build_pac(mesh, source))
    high, *lower = (level.submeshes[0].vertices for level in pac_cloth_lods(out))
    assert high[side][0] == pytest.approx(-.25, abs=.0001)
    assert len(lower) == 3
    for vertices in lower:
        assert vertices[0][0] == pytest.approx(-.25 if side == 0 else 0., abs=.0001)


def test_finish_and_export_report_describe_only_the_opted_in_bytes(tmp_path):
    source, service, session = _open_exact_session(tmp_path / "session")
    sid = session.authoritative_session_id
    try:
        ref = _candidate_reference(session, request_id=5, first_x=.15)
        session.apply_candidate({**_request(session, "transaction_request", 5), "candidate": ref})
        session.finish(_request(session, "finish_request", 6))
        snap = service.capture_export_snapshot(sid)
        assert can_transfer_pac_shape(service._session(sid)) and can_transfer_pac_shape(snap)
        original, _ = service.rebuild_result_from_snapshot(snap)
        result, report = service.rebuild_result_from_snapshot(snap, transfer_pac_shape=True)
        assert report == result.report
        assert report.edited_lods == (0, 1, 2, 3)
        assert report.export_snapshot["pac_shape_transfer_lods"] == [1, 2, 3]
        assert report.rebuilt_asset_hash == hashlib.sha256(result.data).hexdigest()
        assert result.data == transfer_pac_lod_positions(source, original.data)[0] != original.data
        assert service.rebuild_result_from_snapshot(snap)[0].data == original.data
    finally:
        if not session.closed:
            session.cancel()
        service.close_edit_session(sid, force_without_saving=True)
