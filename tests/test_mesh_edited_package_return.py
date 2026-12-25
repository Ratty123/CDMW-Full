"""A mesh exported after Subdivide, Delete or Duplicate keeps that edit when the file comes back."""

from __future__ import annotations

import copy
import json

import pytest

from cdmw.modding.mesh_native_core import native_mesh_core_available
from cdmw.modding.mesh_parser import ParsedMesh, SubMesh, parse_mesh
from cdmw.services.mesh_package_return import returned_onto_edited_mesh
from tests.test_mesh_rust_authoring import _move_exported_vertex
from tests.test_mesh_rust_authoring_exact_output import _open_exact_session, _request
from tests.test_mesh_rust_replacement import command
from tests.test_static_mesh_package_return import _open

needs_native = pytest.mark.skipif(not native_mesh_core_available(), reason="needs the native mesh core")


@pytest.fixture(params=["pam", "pamlod", "pac"])
def opened(request, tmp_path):
    if request.param == "pac":
        _source, service, session = _open_exact_session(tmp_path / "session")
        name = "owned-rust-exact.pac"
    else:
        service, session = _open(tmp_path, request.param)
        name = f"stone.{request.param}"
    yield service, session, name
    if not session.closed:
        session.cancel()
    service.close_edit_session(session.authoritative_session_id, force_without_saving=True)


def _mesh(session):
    return session.shadow_service.working_mesh(session.shadow_session_id, clone=True)


def _shape(mesh):
    return [(len(part.vertices), len(part.faces)) for part in mesh.submeshes]


def _edit(session, action):
    chosen = {"vertices_by_submesh": {}, "edges_by_submesh": {}, "faces_by_submesh": {}, "source_indices": []}
    if action == "duplicate":
        chosen["source_indices"] = [0]
    else:
        chosen["faces_by_submesh"] = {"0": [0]}
    command(session, "topology", {"action": action, "params": {}, "selection": chosen})


@needs_native
@pytest.mark.parametrize("format_name", ["obj", "glb"])
@pytest.mark.parametrize("move", [False, True])
@pytest.mark.parametrize("action", ["subdivide", "duplicate"])
def test_an_edited_mesh_comes_back_with_its_edit(opened, tmp_path, action, format_name, move):
    service, session, name = opened
    _edit(session, action)
    before = _mesh(session)
    target = tmp_path / "export" / f"edited.{format_name}"
    command(session, "export_mesh", {"path": str(target), "format": format_name})
    if move:
        _move_exported_vertex(target, format_name, delta=0.1)
    command(session, "import_editable_package", {"path": str(target)})

    after = _mesh(session)
    assert _shape(after) == _shape(before)
    assert after.submeshes[0].vertices[0][0] - before.submeshes[0].vertices[0][0] == pytest.approx(
        0.1 if move else 0.0, abs=1e-3)
    assert session.finish(_request(session, "finish_request", 90))["status"] == "accepted"
    assert service.validate_export(session.authoritative_session_id).ok
    snapshot = service.capture_export_snapshot(session.authoritative_session_id)
    rebuilt = parse_mesh(service.rebuild_result_from_snapshot(snapshot)[0].data, name)
    # A copied part goes into the record of the part it was made from.
    assert sum(faces for _vertices, faces in _shape(rebuilt)) == sum(faces for _vertices, faces in _shape(before))


@needs_native
def test_the_companion_names_no_game_vertices_for_an_edited_part(opened, tmp_path):
    _service, session, _name = opened
    _edit(session, "subdivide")
    target = tmp_path / "export" / "edited.obj"
    command(session, "export_mesh", {"path": str(target), "format": "obj"})
    companion = json.loads(target.with_name(target.name + ".meta.json").read_text(encoding="utf-8"))
    parts = companion["lods"][0]["submeshes"]
    assert parts[0]["edited_topology"] is True
    assert "raw_vertex_records_sha256" not in parts[0]
    assert not any(part.get("edited_topology") for part in parts[1:])


@needs_native
def test_a_file_from_before_the_edit_is_refused_and_changes_nothing(opened, tmp_path):
    _service, session, _name = opened
    target = tmp_path / "export" / "earlier.obj"
    command(session, "export_mesh", {"path": str(target), "format": "obj"})
    _edit(session, "subdivide")
    before = _shape(_mesh(session))
    with pytest.raises(ValueError, match="are not those of the open mesh. Export the mesh again"):
        command(session, "import_editable_package", {"path": str(target)})
    assert _shape(_mesh(session)) == before


def _part(name="body", offset=0.0):
    return SubMesh(name=name, vertices=[(offset, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)],
                   faces=[(0, 1, 2)], normals=[(0.0, 0.0, 1.0)] * 3, uvs=[(0.0, 0.0)] * 3,
                   source_vertex_map=[0, 1, 2])


def _returned(*parts):
    mesh = ParsedMesh(path="edited.obj", format="obj", submeshes=list(parts))
    mesh._cdmw_import_source_format = "obj"
    mesh._cdmw_sidecar_source_asset_hash = "0" * 64
    return mesh


def test_parts_that_are_still_the_game_files_take_the_exact_way():
    current = ParsedMesh(path="stone.pam", format="pam", submeshes=[_part()])
    assert returned_onto_edited_mesh((_part(),), current, _returned(_part()), ()) is None


def test_another_number_of_parts_is_refused(monkeypatch):
    from cdmw.services import mesh_package_return

    monkeypatch.setattr(mesh_package_return, "is_companion_return", lambda _mesh: True)
    current = ParsedMesh(path="stone.pam", format="pam", submeshes=[_part(), copy.deepcopy(_part("copy"))])
    with pytest.raises(ValueError, match="This file has 1 parts and the open mesh has 2."):
        returned_onto_edited_mesh((_part(),), current, _returned(_part()), ())
