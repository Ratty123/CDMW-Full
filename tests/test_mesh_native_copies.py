"""The native core keeps a copy of each part: it must stay the copy of that part only."""
from __future__ import annotations

import copy
import gc

import pytest

from cdmw.modding import mesh_native_core, mesh_native_report_edits, mesh_native_session_state
from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
from cdmw.services.mesh_service import MeshService


@pytest.fixture(autouse=True)
def _native_core():
    if not mesh_native_core.native_mesh_core_available():
        pytest.skip("native mesh core binary not available")


def _mesh() -> ParsedMesh:
    vertices = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (1.0, 1.0, 0.0), (2.0, 0.0, 0.0)]
    part = SubMesh(
        name="part", material="mat", vertices=vertices, uvs=[(0.0, 0.0)] * 5, normals=[(0.0, 0.0, 1.0)] * 5,
        faces=[(0, 1, 2), (1, 3, 2), (1, 4, 3)], vertex_count=5, face_count=3,
    )
    return ParsedMesh(path="copies.pac", format="pac", submeshes=[part], total_vertices=5, total_faces=3, has_uvs=True)


def _clone(mesh: ParsedMesh) -> ParsedMesh:
    snapshot = mesh_native_core.snapshot_native_mesh_submeshes(mesh)
    assert snapshot is not None
    try:
        result = ParsedMesh()
        assert mesh_native_core.restore_native_mesh_submesh_snapshot(result, snapshot)
        return result
    finally:
        mesh_native_core.dispose_native_mesh_submesh_snapshot(snapshot)


def _move(mesh: ParsedMesh, distance: float) -> None:
    assert mesh_native_core.apply_native_mesh_transform(
        mesh, {0: set(range(5))}, translate=(distance, 0.0, 0.0), scale=(1.0, 1.0, 1.0), rotate=(0.0, 0.0, 0.0),
        pivot=None,
    )


def _delete_first_face(mesh: ParsedMesh):
    return mesh_native_core.apply_native_mesh_delete(mesh, {0: {0}})


def _first_x(mesh: ParsedMesh) -> tuple[float, float]:
    """What Python holds, and what the core holds for the same part."""

    return mesh.submeshes[0].vertices[0][0], _clone(mesh).submeshes[0].vertices[0][0]


@pytest.mark.parametrize("copied", [_clone, copy.deepcopy])
@pytest.mark.parametrize("edit_the_copy", [True, False])
def test_an_edit_leaves_the_native_copy_of_the_other_mesh_alone(copied, edit_the_copy) -> None:
    source = _mesh()
    assert _first_x(source) == (0.0, 0.0)
    other = copied(source)
    edited, untouched = (other, source) if edit_the_copy else (source, other)

    _move(edited, 5.0)

    assert _first_x(edited) == (5.0, 5.0)
    assert _first_x(untouched) == (0.0, 0.0)


def test_a_clone_can_still_be_taken_after_its_source_lost_faces() -> None:
    source = _mesh()
    kept = _clone(source)
    assert _delete_first_face(source) == {0}
    assert len(source.submeshes[0].faces) == 2
    assert _clone(kept).submeshes[0].faces == _mesh().submeshes[0].faces


@pytest.mark.parametrize("times", range(1, 6))
def test_data_replaced_any_number_of_times_is_uploaded_again(times: int) -> None:
    mesh = _mesh()
    _first_x(mesh)
    part = mesh.submeshes[0]
    for _ in range(times):
        part.vertices = [(x + 1.0, y, z) for x, y, z in part.vertices]
    assert _first_x(mesh) == (float(times), float(times))


def test_a_refused_report_does_not_leave_the_edit_in_the_native_copy(monkeypatch) -> None:
    mesh = _mesh()
    _first_x(mesh)
    with monkeypatch.context() as patched:
        patched.setattr(mesh_native_report_edits, "_apply_mesh_edit_report_item", lambda *_args, **_kwargs: None)
        assert _delete_first_face(mesh) is None
    assert _clone(mesh).submeshes[0].faces == mesh.submeshes[0].faces == _mesh().submeshes[0].faces


def test_a_job_without_an_answer_makes_the_next_one_upload_the_part_again(monkeypatch) -> None:
    mesh = _mesh()
    _first_x(mesh)
    service = mesh_native_core._get_native_mesh_core_service(mesh_native_core.find_native_mesh_core_binary())
    run_job = service.run_job

    def answer_lost(command, job_path, report_path, **kwargs):
        run_job(command, job_path, report_path, **kwargs)
        report_path.unlink()

    with monkeypatch.context() as patched:
        patched.setattr(service, "run_job", answer_lost)
        assert _delete_first_face(mesh) is None
    assert _clone(mesh).submeshes[0].faces == mesh.submeshes[0].faces == _mesh().submeshes[0].faces


def test_native_copies_of_meshes_python_let_go_of_are_freed() -> None:
    def copies_held() -> int:
        report = mesh_native_core._run_native_mesh_core_service_job(
            mesh_native_core.find_native_mesh_core_binary(),
            "mesh-session-json",
            {"version": 1, "backend": mesh_native_core.NATIVE_MESH_CORE_BACKEND_ID, "operation": "clear",
             "session_id": "no-such-copy"},
            timeout_seconds=5.0,
        )
        return int(report["native_session_count"])

    _first_x(_mesh())
    gc.collect()
    _first_x(_mesh())
    before = copies_held()
    for _ in range(12):
        _first_x(_mesh())
    gc.collect()
    _first_x(_mesh())
    assert copies_held() <= before + 2
    assert len(mesh_native_session_state._native_mesh_slots) <= copies_held()


def test_closing_an_older_edit_leaves_the_newer_one_of_the_same_file_open() -> None:
    """Reopening a file uses the same session name while the edit before it is saved and closed."""

    from cdmw.domain.mesh import MeshEditCommand, MeshEditSelection

    name = "mesh-editor-archive:copies.pac"
    older, newer = MeshService(), MeshService()
    move = MeshEditCommand(
        "transform", selection=MeshEditSelection.from_maps(vertices_by_submesh={0: {0}}), params={"translate": (1.0, 0.0, 0.0)},
    )
    older.open_edit_session(_mesh(), session_id=name)
    older.apply_command(name, move)
    newer.open_edit_session(_mesh(), session_id=name)
    newer.apply_command(name, move)

    older.close_edit_session(name, force_without_saving=True)
    try:
        result = newer.apply_command(name, move)
        assert not result.diagnostics, result.diagnostics
        assert newer.working_mesh(name).submeshes[0].vertices[0] == pytest.approx((2.0, 0.0, 0.0))
    finally:
        newer.close_edit_session(name, force_without_saving=True)


def test_an_older_edit_still_open_takes_its_own_geometry_back() -> None:
    from cdmw.domain.mesh import MeshEditCommand, MeshEditSelection

    name = "mesh-editor-archive:copies.pac"
    older, newer = MeshService(), MeshService()
    move = MeshEditCommand(
        "transform", selection=MeshEditSelection.from_maps(vertices_by_submesh={0: {0}}), params={"translate": (1.0, 0.0, 0.0)},
    )
    try:
        older.open_edit_session(_mesh(), session_id=name)
        for _ in range(3):
            older.apply_command(name, move)
        older.working_mesh(name)
        newer.open_edit_session(_mesh(), session_id=name)
        newer.apply_command(name, move)
        older.apply_command(name, move)
        assert older.working_mesh(name).submeshes[0].vertices[0] == pytest.approx((4.0, 0.0, 0.0))
    finally:
        older.close_edit_session(name, force_without_saving=True)
        newer.close_edit_session(name, force_without_saving=True)
