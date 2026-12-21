"""A PAM part's faces count from that part's own first vertex, in shared buffers too."""

import copy
import struct

import pytest

from cdmw.modding.mesh_importer import build_mesh
from cdmw.modding.mesh_pam_builder import build_pam, pam_readback_problem
from cdmw.modding.mesh_parser import parse_pam
from tests.static_mesh_fixtures import two_part_pam

PATH = "object/stone.pam"
GEOMETRY = 0x410 + 2 * 0x218
INDICES = GEOMETRY + 8 * 20


def _payload():
    """The owned two-part PAM with its second quad raised, so the Parts cannot be confused."""
    data = bytearray(two_part_pam())
    for vertex in range(4, 8):
        struct.pack_into("<H", data, GEOMETRY + vertex * 20 + 4, 65535)
    return bytes(data)


def _corners(mesh):
    return [[(part.vertices[index], part.uvs[index]) for face in part.faces for index in face]
            for part in mesh.submeshes]


def _assert_same_corners(mesh, wanted):
    for part, expected in zip(_corners(mesh), _corners(wanted), strict=True):
        assert len(part) == len(expected)
        for (point, uv), (point2, uv2) in zip(part, expected):
            assert point == pytest.approx(point2, abs=1e-4)
            assert uv == pytest.approx(uv2, abs=1e-3)


def _uv_edit():
    original = parse_pam(_payload(), PATH)
    mesh = copy.deepcopy(original)
    for part in mesh.submeshes:
        part.uvs = [(u + .01, v) for u, v in part.uvs]
    return original, mesh


def test_uv_edit_keeps_every_part_of_a_shared_buffer():
    _original, mesh = _uv_edit()
    rebuilt = build_pam(mesh, _payload())
    _assert_same_corners(parse_pam(rebuilt, PATH), mesh)
    entry = struct.unpack_from("<IIII", rebuilt, 0x410 + 0x218)
    assert entry == (4, 6, 4, 6)
    assert struct.unpack_from("<6H", rebuilt, INDICES + entry[3] * 2) == (0, 1, 2, 1, 3, 2)


def test_faces_deleted_from_the_first_part_leave_the_second_alone():
    original, mesh = _uv_edit()
    first = mesh.submeshes[0]
    first.faces, first.face_count = first.faces[:1], 1
    rebuilt = parse_pam(build_pam(mesh, _payload()), PATH)
    assert [len(part.faces) for part in rebuilt.submeshes] == [1, 2]
    assert _corners(rebuilt)[1] == [(pytest.approx(point, abs=1e-4), pytest.approx(uv, abs=1e-3))
                                    for point, uv in _corners(mesh)[1]]
    assert len(original.submeshes[0].faces) == 2


def _file_wide(data):
    """The same PAM with the second part numbered from the start of the file."""
    result = bytearray(data)
    rows = struct.unpack_from("<6H", data, INDICES + 12)
    struct.pack_into("<6H", result, INDICES + 12, *(index + 4 for index in rows))
    return bytes(result)


def test_readback_names_the_part_whose_faces_did_not_survive():
    original, mesh = _uv_edit()
    rebuilt = build_pam(mesh, _payload())
    assert pam_readback_problem(mesh, parse_pam(rebuilt, PATH), original) == ""
    assert "wood" in pam_readback_problem(mesh, parse_pam(_file_wide(rebuilt), PATH), original)


def test_the_native_writer_keeps_every_part_of_a_shared_buffer(monkeypatch, tmp_path):
    from cdmw.core import mesh_native, mesh_native_parity

    if mesh_native.find_native_preview_core_binary() is None:
        pytest.skip("Native Preview Core build is required")
    # The native writer waits behind a parity manifest; this asks it directly.
    monkeypatch.setattr(mesh_native_parity, "mesh_native_parity_manifest_path", lambda: tmp_path)
    monkeypatch.setattr(mesh_native_parity, "native_mesh_rebuild_parity_enabled", lambda *_args: True)
    monkeypatch.setattr(mesh_native_parity, "native_mesh_full_rebuild_parity_enabled", lambda *_args: True)
    original, mesh = _uv_edit()
    first = mesh.submeshes[0]
    first.faces, first.face_count = first.faces[:1], 1
    rebuilt = mesh_native.build_mesh_native(mesh, _payload())
    assert rebuilt is not None
    assert pam_readback_problem(mesh, parse_pam(rebuilt, PATH), original) == ""
    _assert_same_corners(parse_pam(rebuilt, PATH), mesh)


def test_a_native_result_that_does_not_read_back_gives_way_to_the_python_writer(monkeypatch):
    _original, mesh = _uv_edit()
    wrong = _file_wide(build_pam(mesh, _payload()))
    monkeypatch.setattr("cdmw.core.mesh_native.build_mesh_native", lambda *_args, **_kwargs: wrong)
    _assert_same_corners(parse_pam(build_mesh(mesh, _payload()), PATH), mesh)


def test_a_result_that_never_reads_back_is_refused(monkeypatch):
    _original, mesh = _uv_edit()
    monkeypatch.setattr("cdmw.core.mesh_native.build_mesh_native", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("cdmw.modding.mesh_importer.build_pam",
                        lambda edited, data: _file_wide(build_pam(edited, data)))
    with pytest.raises(ValueError, match="does not read back with the faces of mesh_01_wood"):
        build_mesh(mesh, _payload())


def test_a_part_too_large_for_its_index_type_is_refused():
    _original, mesh = _uv_edit()
    part = mesh.submeshes[1]
    part.vertices = part.vertices * 16385
    part.uvs = part.uvs * 16385
    part.normals = part.normals * 16385 if part.normals else []
    part.vertex_count = len(part.vertices)
    with pytest.raises(ValueError, match="65,536"):
        build_pam(mesh, _payload())
