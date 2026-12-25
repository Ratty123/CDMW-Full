"""After an import the mesh commands still work, and every part stays one of the game file's own."""

from __future__ import annotations

import pytest

from cdmw.modding.mesh_native_core import native_mesh_core_available
from cdmw.modding.mesh_parser import parse_mesh
from cdmw.services.mesh_replacement_added_parts import SEPARATE_REFUSAL
from tests.test_mesh_rust_authoring_exact_output import _open_exact_session, _request
from tests.test_mesh_rust_replacement import command, prepare_source

pytestmark = pytest.mark.skipif(not native_mesh_core_available(), reason="needs the native mesh core")


@pytest.fixture
def imported(tmp_path):
    _source, service, session = _open_exact_session(tmp_path / "session")
    key = prepare_source(session, tmp_path)["state"]["replacement"]["pending"]["targets"][0]["id"]
    command(session, "replacement_apply", {"targets": [key], "materials": "original"})
    yield service, session, key
    if not session.closed:
        session.cancel()
    service.close_edit_session(session.authoritative_session_id, force_without_saving=True)


def _shape(session):
    return [(len(part.vertices), len(part.faces))
            for part in session.shadow_service.working_mesh(session.shadow_session_id).submeshes]


def _selection(faces=(), parts=()):
    return {"vertices_by_submesh": {}, "edges_by_submesh": {},
            "faces_by_submesh": {"0": list(faces)} if faces else {}, "source_indices": list(parts)}


def _run(session, action, params=None, **chosen):
    name = "mesh_action" if action == "mirror" else "topology"
    return command(session, name, {"action": action, "params": params or {}, "selection": _selection(**chosen)})


def _built(service, session):
    session.finish(_request(session, "finish_request", 90))
    snapshot = service.capture_export_snapshot(session.authoritative_session_id)
    data = service.rebuild_result_from_snapshot(snapshot)[0].data
    return [(len(part.vertices), len(part.faces)) for part in parse_mesh(data, "owned-rust-exact.pac").submeshes]


@pytest.mark.parametrize("action,params,shape", [
    ("subdivide", {}, (6, 4)),
    ("duplicate", {}, (6, 2)),
    ("mirror", {"axis": "x"}, (6, 2)),
])
def test_added_geometry_goes_into_the_imported_part(imported, action, params, shape):
    service, session, _key = imported
    assert _shape(session) == [(3, 1)]
    state = _run(session, action, params, **({"faces": [0]} if action == "subdivide" else {"parts": [0]}))["state"]
    assert _shape(session) == [shape]
    # The editor offers these commands, but no way to make a part of its own.
    assert state["rebuilt_file_parts"] == 1 and state["file_parts_only"] is True
    if action != "subdivide":
        chosen = session.shadow_service._session(session.shadow_session_id).selection.face_map()
        assert {part: tuple(faces) for part, faces in chosen.items()} == {0: (1,)}
    assert _built(service, session) == [shape]


def test_a_copy_is_one_undo_step(imported):
    _service, session, _key = imported
    _run(session, "duplicate", parts=[0])
    session.shadow_service.undo(session.shadow_session_id)
    assert _shape(session) == [(3, 1)]
    session.shadow_service.redo(session.shadow_session_id)
    assert _shape(session) == [(6, 2)]


def test_create_part_says_what_to_do_instead(imported):
    _service, session, _key = imported
    _run(session, "subdivide", faces=[0])
    with pytest.raises(Exception, match="Use Split to detach the faces") as refused:
        _run(session, "separate", faces=[0])
    assert str(refused.value) == SEPARATE_REFUSAL
    assert _shape(session) == [(6, 4)]


def test_an_import_joins_the_copies_made_before_it(tmp_path):
    _source, service, session = _open_exact_session(tmp_path / "session")
    try:
        before = _shape(session)[0]
        _run(session, "duplicate", parts=[0])
        assert len(_shape(session)) == 2
        key = session.state_payload()["replacement"]["parts"][0]["id"]
        # A setting of the part is enough to change the output; the copy moves into the part.
        prepared = prepare_source(session, tmp_path)["state"]["replacement"]["pending"]
        assert key in {row["id"] for row in prepared["targets"]}
        command(session, "replacement_apply", {"targets": [key], "materials": "original"})
        assert len(_shape(session)) == 1 and _shape(session)[0] != before
    finally:
        if not session.closed:
            session.cancel()
        service.close_edit_session(session.authoritative_session_id, force_without_saving=True)


def test_a_result_the_file_cannot_hold_is_refused_before_it_runs(imported, monkeypatch):
    _service, session, _key = imported
    monkeypatch.setattr("cdmw.services.mesh_single_file_rebuild.TOPOLOGY_MAX_PAC_VERTEX_COUNT", 5)
    with pytest.raises(Exception, match="would have 6 vertices; a game file part holds at most 5"):
        _run(session, "subdivide", faces=[0])
    assert _shape(session) == [(3, 1)]
