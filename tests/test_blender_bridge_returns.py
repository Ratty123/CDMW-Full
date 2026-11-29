"""T1: Review, Apply, Fast Apply and the return routes, against a fake Blender peer."""

from __future__ import annotations

import time

import pytest

from cdmw.services.blender_bridge.controller import BlenderBridgeController, BlenderBridgeError
from tests.blender_bridge_helpers import FakeBlender, move_glb_vertex
from tests.test_blender_bridge_link import fake_blender_exe, run


@pytest.fixture
def linked(tmp_path, request):
    """An exact Mesh Editor session with a connected fake Blender that holds the package."""

    from tests.test_mesh_rust_authoring_exact_output import _open_exact_session

    fixture = getattr(request, "param", None)
    if fixture == "cloth":
        from tests.test_mesh_cloth_influence import cloth_fixture

        monkey = pytest.MonkeyPatch()
        monkey.setattr("tests.test_mesh_rust_authoring_exact_output._pac_fixture", lambda **kw: cloth_fixture())
    source, service, session = _open_exact_session(tmp_path / "session")
    controller = BlenderBridgeController(tmp_path / "ws", launch=lambda command: 4242, alive=lambda pid: True)
    session.blender_bridge = controller
    run(session, "blender_bridge_edit", {"_blender": fake_blender_exe(tmp_path)})
    peer = FakeBlender(controller.link.root, controller.link.link_id)
    peer.hello()
    controller.poll()
    peer.receive()
    yield source, service, session, controller, peer
    controller.close()
    if not session.closed:
        session.cancel()
    service.close_edit_session(session.authoritative_session_id, force_without_saving=True)
    if fixture == "cloth":
        monkey.undo()


def _working(session):
    return session.shadow_service.working_mesh(session.shadow_session_id, clone=True).submeshes[0]


def _send_moved(peer, controller, vertex=1, delta=(0.0, 0.0, 0.05)):
    mesh = peer.package["parts"][0]["mesh"]
    peer.send_glb(move_glb_vertex(peer.original_glb(), mesh, vertex, delta))
    events = controller.poll()
    assert [e["kind"] for e in events] == ["return_ready"]


def test_review_then_apply_is_one_undo_step_and_reports_back(linked):
    _source, _service, session, controller, peer = linked
    before = _working(session).vertices
    _send_moved(peer, controller)
    review = run(session, "blender_bridge_review")["result"]
    assert review["outcome"] == "review"
    state = review["blender_bridge"]["review"]
    assert [(p["name"], p["moved"]) for p in state["parts"]] == [(_working(session).name, 1)]
    assert state["pauses"] == [] and state["route"] == "edit"
    assert _working(session).vertices == before  # nothing applies before Apply (I2)
    result = run(session, "blender_bridge_apply", {"token": state["token"]})["result"]
    after = _working(session).vertices
    assert after[1] != before[1] and after[0] == before[0]
    peer.receive()
    outcome = peer.results()[-1]
    assert outcome["outcome"] == "applied" and outcome["synced_revision"] == result["mesh_revision"]
    run(session, "undo")
    assert _working(session).vertices == before
    with pytest.raises(Exception, match="out of date"):
        run(session, "blender_bridge_apply", {"token": state["token"]})


def test_fast_apply_applies_a_clean_edit_without_review(linked):
    _source, _service, session, controller, peer = linked
    before = _working(session).vertices
    run(session, "blender_bridge_fast_apply", {"enabled": True})
    _send_moved(peer, controller)
    result = run(session, "blender_bridge_review")["result"]
    assert "mesh_revision" in result and result["blender_bridge"]["review"] is None
    assert _working(session).vertices != before
    peer.receive()
    assert peer.results()[-1]["outcome"] == "applied"
    assert "Fast Apply" in result["blender_bridge"]["message"]


def test_fast_apply_pauses_when_cdmw_also_changed_and_needs_a_stated_choice(linked):
    from tests.test_mesh_rust_authoring_exact_output import _apply_position_edit

    _source, _service, session, controller, peer = linked
    run(session, "blender_bridge_fast_apply", {"enabled": True})
    _apply_position_edit(session)  # CDMW changes after the package was sent
    _send_moved(peer, controller, vertex=2)
    review = run(session, "blender_bridge_review")["result"]
    assert review["outcome"] == "review" and "BOTH_CHANGED" in review["pause_reasons"]
    token = review["blender_bridge"]["review"]["token"]
    with pytest.raises(Exception, match="Both sides changed"):
        run(session, "blender_bridge_apply", {"token": token})
    run(session, "blender_bridge_apply", {"token": token, "choice": "apply_blender"})
    peer.receive()
    assert peer.results()[-1]["outcome"] == "applied"


def test_update_blender_instead_supersedes_the_return(linked):
    _source, _service, session, controller, peer = linked
    _send_moved(peer, controller)
    run(session, "blender_bridge_review")
    run(session, "blender_bridge_update_blender", {"_blender": fake_blender_exe(controller.workspace)})
    got = peer.receive()
    assert [m["type"] for m in got] == ["return_result", "package_ready"]
    assert got[0]["body"]["outcome"] == "superseded" and peer.generation == 2


def test_discard_reports_discarded(linked):
    _source, _service, session, controller, peer = linked
    before = _working(session).vertices
    _send_moved(peer, controller)
    run(session, "blender_bridge_discard")
    peer.receive()
    assert peer.results()[-1]["outcome"] == "discarded"
    assert _working(session).vertices == before


@pytest.mark.parametrize("linked", ["cloth"], indirect=True)
def test_heavy_cloth_displacement_pauses_fast_apply_and_names_the_cloth_panel(linked):
    _source, _service, session, controller, peer = linked
    assert peer.package["parts"][0]["has_cloth_binding"]
    run(session, "blender_bridge_fast_apply", {"enabled": True})
    _send_moved(peer, controller, vertex=2, delta=(0.4, 0.0, 0.0))
    review = run(session, "blender_bridge_review")["result"]
    assert review["outcome"] == "review" and "CLOTH_DISPLACED" in review["pause_reasons"]
    warning = next(w for w in review["blender_bridge"]["review"]["warnings"] if w["code"] == "CLOTH_DISPLACED")
    assert "Cloth / Guides" in warning["text"]


@pytest.mark.parametrize("linked", ["cloth"], indirect=True)
def test_a_replacement_return_warns_it_drops_cloth_and_goes_to_import_replacement(linked):
    _source, _service, session, controller, peer = linked
    peer.send_glb(peer.original_glb(), route="replacement")
    controller.poll()
    review = run(session, "blender_bridge_review")["result"]
    assert review["outcome"] == "review"
    assert {"TOPOLOGY", "PAC_SKIN_GATE_DISABLED"} <= set(review["pause_reasons"])
    token = review["blender_bridge"]["review"]["token"]
    with pytest.raises(Exception, match="Import Replacement"):
        run(session, "blender_bridge_apply", {"token": token})
    staged = controller.replacement_handoff(token)
    assert staged.assets[0].glb.is_file() and controller.pending_cloth_drop
    assert controller.link.private_root in staged.assets[0].glb.parents
    peer.receive()
    assert peer.results() == []  # nothing is applied yet
    controller.complete_replacement(applied=True)
    peer.receive()
    assert peer.results()[-1]["outcome"] == "applied"


def test_an_edit_whose_topology_changed_is_refused_by_cdmw_too(linked):
    from cdmw.services.blender_bridge.package import rewrite_glb_json

    _source, _service, session, controller, peer = linked
    mesh = peer.package["parts"][0]["mesh"]

    def drop_a_triangle(document):
        primitive = next(m for m in document["meshes"] if m["name"] == mesh)["primitives"][0]
        document["accessors"][primitive["indices"]]["count"] -= 3

    peer.send_glb(rewrite_glb_json(peer.original_glb(), drop_a_triangle))
    controller.poll()
    result = run(session, "blender_bridge_review")["result"]
    assert result["outcome"] == "refused"
    peer.receive()
    assert peer.results()[-1]["outcome"] == "refused"
    assert "TOPOLOGY_CHANGED" in peer.results()[-1]["reasons"][0]


@pytest.mark.parametrize("tamper", ["rename", "digest", "ids"])
def test_untrusted_returns_are_refused_before_import(linked, tamper):
    from cdmw.services.blender_bridge.package import rewrite_glb_json

    _source, _service, session, controller, peer = linked
    before = _working(session).vertices
    mesh = peer.package["parts"][0]["mesh"]
    data = peer.original_glb()
    if tamper == "rename":
        data = rewrite_glb_json(data, lambda d: next(m for m in d["meshes"] if m["name"] == mesh).update(name="Other"))
    if tamper == "ids":
        data = rewrite_glb_json(data, lambda d: next(m for m in d["meshes"] if m["name"] == mesh)["primitives"][0][
            "attributes"].pop("_CDMW_VERTEX_ID"))
    message = peer.send_glb(data)
    if tamper == "digest":
        returned = controller.link.root / message["body"]["files"][0]["path"]
        returned.write_bytes(returned.read_bytes()[:-4] + b"\0\0\0\0")
    controller.poll()
    result = run(session, "blender_bridge_review")["result"]
    assert result["outcome"] == "refused"
    peer.receive()
    reason = peer.results()[-1]["reasons"][0]
    assert {"rename": "PART_MISSING", "digest": "PAYLOAD_DIGEST", "ids": "ID_MISSING"}[tamper] in reason
    assert _working(session).vertices == before


def test_edit_in_blender_and_apply_stop_during_an_archive_refit(linked):
    _source, service, session, controller, peer = linked
    shadow = session.shadow_service._session(session.shadow_session_id)
    _send_moved(peer, controller)
    review = run(session, "blender_bridge_review")["result"]
    shadow.archive_refit_context = object()
    try:
        with pytest.raises(Exception, match="Finish this refit first"):
            run(session, "blender_bridge_apply", {"token": review["blender_bridge"]["review"]["token"]})
        with pytest.raises(Exception, match="Finish this refit first"):
            run(session, "blender_bridge_edit", {"_blender": "blender.exe"})
    finally:
        shadow.archive_refit_context = None


def test_an_active_fit_profile_discloses_the_bake_and_pauses_fast_apply(linked, monkeypatch):
    # Forces the profile flag: building a real Morph profile is out of this test's reach,
    # so this proves the disclosure and the pause, not a fitted round trip.
    _source, _service, session, controller, peer = linked
    monkeypatch.setattr(BlenderBridgeController, "_morph_active", staticmethod(lambda authoring: True))
    run(session, "blender_bridge_fast_apply", {"enabled": True})
    _send_moved(peer, controller)
    review = run(session, "blender_bridge_review")["result"]
    assert review["outcome"] == "review" and "FIT_BAKE" in review["pause_reasons"]
    state = review["blender_bridge"]["review"]
    assert state["fit_active"] and "one Undo step" in state["warnings"][0]["text"]
    run(session, "blender_bridge_apply", {"token": state["token"]})
    peer.receive()
    # Nothing bakes the Fit, so Blender is never told it was baked.
    assert peer.results()[-1]["fit_baked"] is False


def test_fast_apply_decision_rules():
    from cdmw.domain.mesh.blender_bridge import fast_apply_decision

    assert fast_apply_decision(enabled=False, route="edit", pauses=[]) == (False, ("FAST_APPLY_OFF",))
    assert fast_apply_decision(enabled=True, route="edit", pauses=[]) == (True, ())
    assert fast_apply_decision(enabled=True, route="replacement", pauses=[]) == (False, ("TOPOLOGY",))
    for code in ("BOTH_CHANGED", "FIT_BAKE", "CLOTH_DISPLACED", "TEXTURE_OVERWRITE"):
        assert fast_apply_decision(enabled=True, route="edit", pauses=[code]) == (False, (code,))


def test_a_return_from_an_older_package_is_superseded(linked):
    _source, _service, session, controller, peer = linked
    peer.send_glb(peer.original_glb(), generation=peer.generation - 1)
    controller.poll()
    result = run(session, "blender_bridge_review")["result"]
    assert result["outcome"] == "superseded"
    peer.receive()
    assert peer.results()[-1]["outcome"] == "superseded"


@pytest.mark.parametrize("field", ["asset_id", "texture"])
def test_message_text_never_names_a_staged_file(linked, field):
    from cdmw.blender_addon.cdmw_blender_bridge.core import protocol

    _source, _service, session, controller, peer = linked
    folder = controller.link.root / "returns" / "evil"
    folder.mkdir(parents=True)
    glb = folder / "a.glb"
    glb.write_bytes(peer.original_glb())
    files = [protocol.file_ref(controller.link.root, glb, role="asset",
                               asset_id="../../escape" if field == "asset_id" else "asset")]
    if field == "texture":
        png = folder / "albedo.png"
        png.write_bytes(b"\x89PNG\r\n\x1a\n")
        files.append(protocol.file_ref(controller.link.root, png, role="texture", texture_role="albedo",
                                       asset_id="../../escape", part_index=0))
    peer.mailbox.send("return_ready", {"route": "replacement", "files": files, "generation": peer.generation})
    controller.poll()
    result = run(session, "blender_bridge_review")["result"]
    assert result["outcome"] == "refused"
    assert not any("escape" in str(p) for p in controller.link.private_root.rglob("*"))


def test_replacement_review_populates_parts_from_glb_verification_and_clears_waiting_on_handoff(linked):
    _source, _service, session, controller, peer = linked
    mesh = peer.package["parts"][0]["mesh"]
    peer.send_glb(peer.original_glb(), route="replacement")
    controller.poll()
    review = run(session, "blender_bridge_review")["result"]
    assert review["outcome"] == "review"
    review_state = review["blender_bridge"]["review"]
    assert len(review_state["parts"]) == 1
    assert review_state["parts"][0]["name"] == _working(session).name
    assert review_state["parts"][0]["vertices"] >= 1
    assert review["blender_bridge"]["return_waiting"] is not None

    staged = controller.replacement_handoff(review_state["token"])
    assert controller.handoff_seq == staged.seq
    state_during_handoff = controller.state()
    assert state_during_handoff["return_waiting"] is None
    assert state_during_handoff["review"] is None
    controller.complete_replacement(applied=False)
