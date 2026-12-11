"""T1: Review, Apply, Fast Apply and the return routes, against a fake Blender peer."""

from __future__ import annotations

from pathlib import Path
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


@pytest.mark.parametrize("hidden_copy", [1, 2])
def test_free_edit_return_preserves_hidden_copies_and_source_indices(linked, tmp_path, hidden_copy):
    from cdmw.domain.mesh import MeshEditCommand, MeshEditSelection

    _source, _service, session, controller, peer = linked
    run(session, "configure_output_policy", {"policy": "free_edit_rebuild", "destination": str(tmp_path / "out")})
    service, sid = session.shadow_service, session.shadow_session_id
    selection = MeshEditSelection.from_maps(faces_by_submesh={0: (0,)})
    service.apply_command(sid, MeshEditCommand("select", selection=selection, params={"operation": "replace"}))
    service.copy_selection(sid, target="face")
    service.paste_selection(sid)
    service.paste_selection(sid)
    service.set_geometry_layer_visibility(sid, f"selection-copy-{hidden_copy}", False)
    before = service.working_mesh(sid, clone=True).submeshes
    assert len(before) == 3
    run(session, "blender_bridge_edit", {"_blender": fake_blender_exe(tmp_path), "include_textures": True})
    peer.receive()
    visible_copy = 3 - hidden_copy
    rows = peer.package["parts"]
    assert [row["source_part_index"] for row in rows] == [0, visible_copy]
    edited = move_glb_vertex(peer.original_glb(), rows[1]["mesh"], 1, (0.0, 0.0, 0.05))
    peer.send_glb(edited)
    controller.poll()
    review = run(session, "blender_bridge_review")["result"]["blender_bridge"]["review"]
    assert [p["index"] for p in review["parts"] if p["moved"]] == [visible_copy]
    run(session, "blender_bridge_apply", {"token": review["token"]})
    after = service.working_mesh(sid, clone=True).submeshes
    assert len(after) == 3
    assert after[hidden_copy].vertices == before[hidden_copy].vertices
    assert after[visible_copy].vertices[1] != before[visible_copy].vertices[1]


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


def test_mesh_edit_after_review_needs_a_new_review_before_apply(linked):
    from tests.test_mesh_rust_authoring_exact_output import _apply_position_edit

    _source, _service, session, controller, peer = linked
    _send_moved(peer, controller, vertex=2)
    review = run(session, "blender_bridge_review")["result"]["blender_bridge"]["review"]
    _apply_position_edit(session)
    local = _working(session).vertices
    with pytest.raises(Exception, match="out of date"):
        run(session, "blender_bridge_apply", {"token": review["token"], "choice": "apply_blender"})
    assert _working(session).vertices == local
    assert controller.state()["review"] is None
    assert controller.state()["return_waiting"] is not None
    refreshed = run(session, "blender_bridge_review")["result"]["blender_bridge"]["review"]
    assert "BOTH_CHANGED" in refreshed["pauses"]
    assert refreshed["token"] != review["token"]
    run(session, "blender_bridge_apply", {"token": refreshed["token"], "choice": "apply_blender"})


def test_mesh_edit_after_review_needs_a_new_review_before_replacement(linked):
    from cdmw.ui.mesh_editor.blender_bridge_flow import prepare_blender_bridge_event
    from tests.test_mesh_rust_authoring_exact_output import _apply_position_edit

    _source, _service, session, controller, peer = linked
    peer.send_glb(peer.original_glb(), route="replacement")
    controller.poll()
    review = run(session, "blender_bridge_review")["result"]["blender_bridge"]["review"]
    _apply_position_edit(session)
    with pytest.raises(Exception, match="out of date"):
        prepare_blender_bridge_event(None, session, {
            "command": "replacement_choose", "arguments": {"blender_bridge_token": review["token"]},
        })
    assert controller.handoff_seq is None
    assert controller.state()["review"] is None
    assert controller.state()["return_waiting"] is not None


def test_newer_return_invalidates_the_review_and_keeps_the_latest_edit(linked):
    _source, _service, session, controller, peer = linked
    before = _working(session).vertices
    _send_moved(peer, controller, vertex=1)
    first = run(session, "blender_bridge_review")["result"]["blender_bridge"]["review"]
    _send_moved(peer, controller, vertex=2)
    assert controller.state()["review"] is None
    with pytest.raises(Exception, match="out of date"):
        run(session, "blender_bridge_apply", {"token": first["token"]})
    assert _working(session).vertices == before
    second = run(session, "blender_bridge_review")["result"]["blender_bridge"]["review"]
    run(session, "blender_bridge_apply", {"token": second["token"]})
    assert _working(session).vertices[1] == before[1]
    assert _working(session).vertices[2] != before[2]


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
def test_a_replacement_return_explains_cloth_transfer_and_allows_manual_mapping(linked):
    _source, _service, session, controller, peer = linked
    peer.send_glb(peer.original_glb(), route="replacement")
    controller.poll()
    review = run(session, "blender_bridge_review")["result"]
    assert review["outcome"] == "review"
    assert {"TOPOLOGY", "CLOTH_TRANSFER"} <= set(review["pause_reasons"])
    token = review["blender_bridge"]["review"]["token"]
    with pytest.raises(Exception, match="Import Replacement"):
        run(session, "blender_bridge_apply", {"token": token})
    staged = controller.replacement_handoff(token, mesh_revision=session.shadow_service.session_view(session.shadow_session_id).revision)
    assert staged.assets[0].glb.is_file() and not controller.pending_cloth_drop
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

    revision = session.shadow_service.session_view(session.shadow_session_id).revision
    staged = controller.replacement_handoff(review_state["token"], mesh_revision=revision)
    assert controller.handoff_seq == staged.seq
    state_during_handoff = controller.state()
    assert state_during_handoff["return_waiting"] is None
    assert state_during_handoff["review"] is None
    controller.complete_replacement(applied=False)


def test_adopt_hub_return_refuses_mismatched_archive_source_path(linked):
    from cdmw.services.blender_bridge.returns import StagedAsset, StagedReturn

    _source, _service, session, controller, peer = linked
    # Ensure original mesh has an archive path so target-mismatch check fires cleanly.
    working = session.shadow_service.working_mesh(session.shadow_session_id, clone=False)
    working.path = "character/model/1_pc/1_phm/weapon/1_onehandsword/cd_phm_01_sword_0168.pac"
    staged = StagedReturn(
        link_id="hub-test",
        seq=5,
        route="replacement",
        generation=1,
        token="tok5",
        folder=controller.workspace,
        assets=(StagedAsset(asset_id="asset", glb=controller.workspace / "missing.glb", companion=None, renamed={}, verification={}),),
        textures={},
    )
    with pytest.raises(BlenderBridgeError, match="not the open Mesh Editor target"):
        controller.adopt_hub_return(
            session,
            staged,
            {
                "source_path": "character/model/1_pc/1_phm/weapon/1_onehandsword/cd_phm_01_sword_0109.pac",
                "parts": [],
            },
            hub_link=peer,
            on_result=lambda *_a, **_kw: None,
        )


def test_four_part_sword_replacement_compose_preserves_parts_and_added_cube(tmp_path):
    import struct
    from cdmw.modding.mesh_glb_assets import transpose
    from cdmw.modding.mesh_parser import parse_mesh, resolve_pac_bone_palette
    from cdmw.modding.skeleton_parser import Bone, Skeleton
    from cdmw.services.mesh_replacement_import import compose_import, prepare_import
    from cdmw.services.mesh_service import MeshService
    from tests.test_mesh_rust_authoring import _with_resolvable_bone_palette
    from tests.test_scene_importer_gltf import _write_glb

    part_names = (
        "CD_PHM_01_Sword_Handle_0109",
        "cd_phm_01_sword_guard_0109",
        "CD_PHM_01_Blade_0109",
        "CD_PHM_01_Sword_Acc_0109",
    )
    n_lods = 4
    vertices_per_part = 3
    vertex_records = bytearray(len(part_names) * vertices_per_part * 40)
    part_positions = []
    for part_index in range(len(part_names)):
        base_x = part_index * 8000
        tri = ((base_x, 0, 0), (base_x + 4000, 0, 0), (base_x, 4000, 0))
        part_positions.append(tri)
        for local_idx, pos in enumerate(tri):
            rec_off = (part_index * vertices_per_part + local_idx) * 40
            struct.pack_into("<HHH", vertex_records, rec_off, *pos)
            struct.pack_into("<I", vertex_records, rec_off + 16, 0)
            vertex_records[rec_off + 28] = 255
            vertex_records[rec_off + 39] = 63
    indices = struct.pack("<HHH", 0, 1, 2) * len(part_names)
    lod_section = bytes(vertex_records + indices)

    sec0 = bytearray(5 + n_lods * 8)
    sec0[4] = n_lods
    for raw_name in part_names:
        name = raw_name.encode("ascii")
        sec0.extend(bytes([len(name)]) + name)
        sec0.extend(bytes([len(name)]) + name)
        desc = bytearray(64)
        desc[0] = 0x01
        struct.pack_into("<8f", desc, 3, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 1.0, 1.0)
        desc[35:40] = bytes([0x04, 0x00, 0x01, 0x02, 0x03])
        for lod_index in range(n_lods):
            struct.pack_into("<H", desc, 40 + lod_index * 2, vertices_per_part)
            struct.pack_into("<I", desc, 48 + lod_index * 4, 3)
        sec0.extend(desc)

    header = bytearray(0x50)
    header[:4] = b"PAR "
    sections = [bytes(sec0)] + [lod_section] * n_lods
    for index, payload in enumerate(sections):
        struct.pack_into("<I", header, 0x10 + index * 8, 0)
        struct.pack_into("<I", header, 0x10 + index * 8 + 4, len(payload))
    offsets = []
    cursor = len(header)
    for payload in sections:
        offsets.append(cursor)
        cursor += len(payload)
    for lod_index in range(n_lods):
        section_index = n_lods - lod_index
        struct.pack_into("<I", sec0, 5 + lod_index * 4, offsets[section_index])
        struct.pack_into("<I", sec0, 5 + n_lods * 4 + lod_index * 4, offsets[section_index] + len(vertex_records))
    sections[0] = bytes(sec0)
    raw_pac = bytes(header) + b"".join(sections)

    bone_positions = ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    skeleton = Skeleton(
        bones=[Bone(index=i, name=f"bone{i}", name_hash=0x12340000 + i, position=bone_positions[i]) for i in range(4)]
    )
    raw_pac = _with_resolvable_bone_palette(raw_pac, tuple(b.name_hash for b in skeleton.bones))
    sword_path = "character/model/1_pc/1_phm/weapon/1_onehandsword/cd_phm_01_sword_0109.pac"
    mesh = parse_mesh(raw_pac, sword_path)
    mesh._cdmw_original_data = raw_pac
    assert len(mesh.submeshes) == 4
    assert resolve_pac_bone_palette(raw_pac, skeleton) == (0, 1, 2, 3)

    service = MeshService()
    sid = service.open_edit_session(mesh).session_id
    try:
        service._session(sid).skeleton = skeleton
        snapshot = service.capture_export_snapshot(sid)

        def _build_sword_glb(file_path: Path, *, include_extra_cube: bool, edit_mode_cube: bool) -> Path:
            chunks, views, accessors, meshes_json, nodes_json = [], [], [], [], []

            def add_acc(rows, code, kind, component):
                raw = struct.pack("<" + code * sum(len(r) for r in rows), *[v for r in rows for v in r])
                views.append({"buffer": 0, "byteOffset": sum(map(len, chunks)), "byteLength": len(raw)})
                chunks.append(raw + b"\0" * (-len(raw) % 4))
                accessors.append({"bufferView": len(views) - 1, "componentType": component, "count": len(rows), "type": kind})
                return len(accessors) - 1

            parts_spec = []
            for p_idx, pname in enumerate(part_names):
                base_x = p_idx * 0.25
                verts = [(base_x, 0.0, 0.0), (base_x + 0.12, 0.0, 0.0), (base_x, 0.12, 0.0)]
                faces = [(0, 1, 2)]
                if edit_mode_cube and pname == "CD_PHM_01_Blade_0109":
                    # 24 corner-split cube vertices added directly onto the blade part in Edit Mode.
                    for c_idx in range(8):
                        verts.extend([(base_x + 0.05 + 0.01 * c_idx, 0.05, 0.05)] * 3)
                    faces.append((3, 4, 5))
                parts_spec.append((pname, verts, faces))
            if include_extra_cube:
                # 8-vertex weighted Object-Mode Cube near the blade.
                cx = 0.5 + 0.05
                cverts = [
                    (cx, 0.0, 0.0), (cx + 0.04, 0.0, 0.0), (cx + 0.04, 0.04, 0.0), (cx, 0.04, 0.0),
                    (cx, 0.0, 0.04), (cx + 0.04, 0.0, 0.04), (cx + 0.04, 0.04, 0.04), (cx, 0.04, 0.04),
                ]
                parts_spec.append(("Cube", cverts, [(0, 1, 2), (4, 5, 6)]))

            for pname, verts, faces in parts_spec:
                attrs = {
                    "POSITION": add_acc(verts, "f", "VEC3", 5126),
                    "NORMAL": add_acc([(0.0, 0.0, 1.0)] * len(verts), "f", "VEC3", 5126),
                    "TEXCOORD_0": add_acc([(0.0, 0.0)] * len(verts), "f", "VEC2", 5126),
                    "JOINTS_0": add_acc([(0, 0, 0, 0)] * len(verts), "H", "VEC4", 5123),
                    "WEIGHTS_0": add_acc([(1.0, 0.0, 0.0, 0.0)] * len(verts), "f", "VEC4", 5126),
                }
                idx_acc = add_acc(
                    [item for a, b, c in faces for item in ((a,), (b,), (c,))],
                    "H", "SCALAR", 5123,
                )
                meshes_json.append({"name": pname, "primitives": [{"attributes": attrs, "indices": idx_acc, "material": 0}]})
                nodes_json.append({"name": pname, "mesh": len(meshes_json) - 1, "skin": 0})

            joint_start = len(nodes_json)
            inv_acc = add_acc(
                [
                    transpose((1., 0., 0., -bx, 0., 1., 0., -by, 0., 0., 1., -bz, 0., 0., 0., 1.))
                    for bx, by, bz in bone_positions
                ],
                "f", "MAT4", 5126,
            )
            for b, (bx, by, bz) in zip(skeleton.bones, bone_positions):
                nodes_json.append({"name": b.name, "translation": [bx, by, bz]})
            doc = {
                "asset": {"version": "2.0"},
                "buffers": [{"byteLength": sum(map(len, chunks))}],
                "bufferViews": views,
                "accessors": accessors,
                "materials": [{"name": "sword_mat"}],
                "meshes": meshes_json,
                "nodes": nodes_json,
                "skins": [{"joints": list(range(joint_start, joint_start + len(skeleton.bones))), "inverseBindMatrices": inv_acc}],
                "scenes": [{"nodes": list(range(len(nodes_json)))}],
                "scene": 0,
            }
            _write_glb(file_path, doc, b"".join(chunks))
            return file_path

        # Case 1: Edit-Mode cube on Blade (+24 vertices) preserves all 4 parts + cube vertices.
        edit_cube_glb = _build_sword_glb(tmp_path / "edit_cube.glb", include_extra_cube=False, edit_mode_cube=True)
        pending_edit = prepare_import(snapshot, edit_cube_glb)
        composed_edit, _state1 = compose_import(pending_edit, pending_edit.suggested_targets)
        assert [s.name for s in composed_edit.submeshes] == list(part_names)
        assert len(composed_edit.submeshes[2].vertices) == 27

        # Case 2: Separate Object-Mode weighted Cube submesh merges cleanly into blade while keeping all 4 sword parts.
        obj_cube_glb = _build_sword_glb(tmp_path / "obj_cube.glb", include_extra_cube=True, edit_mode_cube=False)
        pending_obj = prepare_import(snapshot, obj_cube_glb)
        assert len(pending_obj.source.mesh.submeshes) == 5
        targets = list(pending_obj.suggested_targets)
        assert targets[4] in pending_obj.target_part_ids
        composed_obj, _state2 = compose_import(pending_obj, targets)
        assert [s.name for s in composed_obj.submeshes] == list(part_names)
        # Blade (index 2) plus the 8-vertex Cube mapped onto one of the 4 parts preserves all vertices.
        assert sum(len(s.vertices) for s in composed_obj.submeshes) == 20
    finally:
        service.close_edit_session(sid)

