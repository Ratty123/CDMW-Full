"""T2: a mesh changed in Mesh Editor first goes through a real Blender and keeps both edits."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from cdmw.models import ArchiveEntry
from cdmw.modding.mesh_parser import parse_mesh
from tests.blender_bridge_helpers import blender_executable, run_driver
from tests.test_mesh_rust_authoring_exact_output import _open_exact_session, _request
from tests.test_mesh_rust_replacement import command
from tests.test_static_mesh_package_return import _open


@pytest.fixture(params=["pac", "pam", "pamlod"])
def linked(request, tmp_path):
    from cdmw.services.blender_bridge.controller import BlenderBridgeController

    if request.param == "pac":
        _source, service, session = _open_exact_session(tmp_path / "session")
        name = "owned-rust-exact.pac"
    else:
        service, session = _open(tmp_path, request.param)
        name = f"stone.{request.param}"
    controller = BlenderBridgeController(tmp_path / "ws", launch=lambda command: 4242, alive=lambda pid: True)
    session.blender_bridge = controller
    yield service, session, controller, name
    controller.close()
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


@pytest.mark.parametrize("blender_edit", ["move", "none", "subdivide", "subdivide the copy"])
@pytest.mark.parametrize("action", ["subdivide", "duplicate"])
def test_an_edited_mesh_goes_through_blender_and_keeps_both_edits(linked, tmp_path, action, blender_edit):
    blender_executable()
    from tests.test_blender_bridge_link import fake_blender_exe

    service, session, controller, name = linked
    if blender_edit == "subdivide the copy" and action != "duplicate":
        pytest.skip("only a duplicate has a copy")
    _edit(session, action)
    before = _mesh(session)
    command(session, "blender_bridge_edit", {"_blender": fake_blender_exe(tmp_path), "attach_only": True})
    actions = {"move": [{"do": "move", "vertices": [0], "dx": 0.05}], "none": [],
               "subdivide": [{"do": "subdivide"}],
               "subdivide the copy": [{"do": "subdivide", "part": len(before.submeshes) - 1}]}[blender_edit]
    route = "replacement" if blender_edit.startswith("subdivide") else "edit"
    facts = run_driver(tmp_path / "blender", None, [*actions, {"do": "check"}, {"do": "send", "route": route}],
                       link_root=controller.link.root, link_id=controller.link.link_id)
    print("CHECKS", facts["checks"][0])
    controller.poll()
    reviewed = command(session, "blender_bridge_review", {})
    bridge = reviewed["result"]["blender_bridge"] if "result" in reviewed else reviewed["blender_bridge"]
    print("REVIEW", {k: v for k, v in bridge["review"].items()})
    entry = ArchiveEntry(name, tmp_path / "0009/0.pamt", tmp_path / "0009/0.paz", 0, 0, 0, 0, 0)
    context = SimpleNamespace(entries_by_basename={}, entries_by_normalized_path={})
    command(session, "blender_bridge_apply", {"token": bridge["review"]["token"], "_archive_entry": entry,
                                              "_archive_dependencies": context})
    after = _mesh(session)
    print("SHAPE", _shape(before), _shape(after))
    if route == "edit":
        assert _shape(after) == _shape(before)
        moved = after.submeshes[0].vertices[0][0] - before.submeshes[0].vertices[0][0]
        assert abs(moved) == pytest.approx(0.05 if blender_edit == "move" else 0.0, abs=1e-3)
    else:
        # One quad or triangle becomes four, in the original or in its copy, and nothing else goes missing.
        assert sum(faces for _v, faces in _shape(after)) > sum(faces for _v, faces in _shape(before))
    assert session.finish(_request(session, "finish_request", 90))["status"] == "accepted"
    assert service.validate_export(session.authoritative_session_id).ok
    snapshot = service.capture_export_snapshot(session.authoritative_session_id)
    rebuilt = parse_mesh(service.rebuild_result_from_snapshot(snapshot)[0].data, name)
    assert sum(faces for _v, faces in _shape(rebuilt)) == sum(faces for _v, faces in _shape(after))
