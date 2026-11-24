"""T2, Slice 2: real Blender in `--background` with worn sets, test poses and the Blender-first hub.

Set CDMW_TEST_BLENDER_EXE; without it these skip, and a skip is not a pass.
"""

from __future__ import annotations

import json
import math
import struct
import time
from pathlib import Path

import pytest

from tests.blender_bridge_helpers import blender_executable, publish_link, run_driver, start_driver
from tests.test_blender_bridge_link import run


def test_a_worn_set_opens_per_piece_returns_only_the_dirty_piece_and_never_the_reference(tmp_path, worn_set_editor):
    blender_executable()
    from cdmw.modding.mesh_glb_interchange import export_glb
    from tests.test_blender_bridge_blender import _cloth_mesh

    editor, controller = worn_set_editor
    _raw, body = _cloth_mesh()
    reference = Path(export_glb(body, str(tmp_path / "body"), "reference", skeleton=body.interchange_skeleton)[0])
    rows = {row["piece"]: row for row in controller.link.package["parts"]}
    before = editor.shadow_service.working_mesh(editor.shadow_session_id, clone=True)
    facts = run_driver(tmp_path / "blender", None, [
        {"do": "load_reference", "path": str(reference)},
        {"do": "move", "part": rows["piece1"]["part_index"], "vertices": [1], "dx": 0.05},
        {"do": "collections"}, {"do": "check"}, {"do": "send", "route": "edit"},
    ], link_root=controller.link.root, link_id=controller.link.link_id)
    collections = facts["collections"]
    assert {"CDMW/source", "CDMW/lower"} <= set(collections) or {"CDMW/owned-rust-exact", "CDMW/lower"} <= set(collections)
    assert collections["CDMW Reference"]["hide_select"] and collections["CDMW Reference"]["objects"]
    assert facts["dirty"] == ["piece1"]
    assert not facts["checks"][0]["blocked"], facts["checks"][0]
    controller.poll()
    message = controller.link.return_waiting
    assert message["body"]["dirty_pieces"] == ["piece1"]
    from cdmw.blender_addon.cdmw_blender_bridge.core import glb_verify, protocol

    returned = protocol.resolve_payload(controller.link.root, message["body"]["files"][0])
    names = {m["name"] for m in glb_verify.verify_glb_file(returned)["meshes"]}
    assert names == {row["mesh"] for row in controller.link.package["parts"]}, "the reference leaked into the return"
    review = run(editor, "blender_bridge_review")["result"]
    run(editor, "blender_bridge_apply", {"token": review["blender_bridge"]["review"]["token"]})
    after = editor.shadow_service.working_mesh(editor.shadow_session_id, clone=True)
    assert after.submeshes[rows["piece0"]["part_index"]].vertices == before.submeshes[rows["piece0"]["part_index"]].vertices
    assert after.submeshes[rows["piece1"]["part_index"]].vertices[1] != before.submeshes[rows["piece1"]["part_index"]].vertices[1]


@pytest.fixture
def worn_set_editor(tmp_path):
    from types import SimpleNamespace

    from cdmw.services.blender_bridge.controller import BlenderBridgeController
    from cdmw.services.mesh_item_set_editing import compose_item_set
    from cdmw.services.mesh_rust_authoring import RustMeshAuthoringSession
    from tests.test_blender_bridge_link import fake_blender_exe
    from tests.test_mesh_pac_topology_serializer import _pac_fixture
    from tests.test_mesh_rust_authoring import _prepared_dds_entry
    from tests.test_mesh_rust_authoring_exact_output import _open_exact_session

    source, authority, initial = _open_exact_session(tmp_path / "initial")
    initial.cancel()
    first = authority.capture_export_snapshot(initial.authoritative_session_id)
    second_data = _pac_fixture(skinned=True)
    mesh = authority.load_mesh_bytes(second_data, "lower.pac", run_roundtrip=True)
    second_id = authority.open_edit_session(mesh, mode="edit", load_layer_project=False).session_id
    second = authority.capture_export_snapshot(second_id)
    authority.close_edit_session(second_id, force_without_saving=True)
    entries = [_prepared_dds_entry(tmp_path, name, data)
               for name, data in ((first.mesh.path, source), ("lower.pac", second_data))]
    combined, context = compose_item_set([(entries[0], first, None, None), (entries[1], second, None, None)])
    key = authority.open_edit_session(combined, mode="edit", load_layer_project=False).session_id
    authority._session(key).archive_refit_context = context
    editor = RustMeshAuthoringSession.create(SimpleNamespace(mesh_service=authority, active_session_id=key),
                                            tmp_path / "set", process_generation=2)
    controller = BlenderBridgeController(tmp_path / "ws", launch=lambda command: 4242, alive=lambda pid: True)
    editor.blender_bridge = controller
    run(editor, "blender_bridge_edit", {"_blender": fake_blender_exe(tmp_path), "attach_only": True})
    yield editor, controller
    controller.close()
    if not editor.closed:
        editor.cancel()
    authority.close_edit_session(key, force_without_saving=True)
    authority.close_edit_session(initial.authoritative_session_id, force_without_saving=True)


def _rotation_delta(degrees):
    c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    return [c, s, 0.0, 0.0, -s, c, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]


def test_a_test_pose_active_at_send_still_returns_the_rest_mesh_byte_identical(tmp_path):
    blender_executable()
    from cdmw.modding.mesh_pac_builder import _pack_pac_normal
    from cdmw.services.blender_bridge.returns import stage_return
    from tests.test_blender_bridge_blender import _cloth_mesh, _lod0_offsets, _rebuild

    raw, mesh = _cloth_mesh()
    data = bytearray(raw)
    for offset in _lod0_offsets(raw):
        word = struct.unpack_from("<I", data, offset + 16)[0]
        struct.pack_into("<I", data, offset + 16, _pack_pac_normal((0, 0, 1), word))
    raw = bytes(data)
    from cdmw.modding.mesh_parser import parse_pac

    mesh2 = parse_pac(raw, "cloth.pac")
    mesh2._cdmw_original_data = raw
    mesh2.interchange_skeleton = mesh.interchange_skeleton
    poses = {"order": ["Rest", "Arms Raised"], "missing": {},
             "poses": {"Rest": {}, "Arms Raised": {"Bone3": _rotation_delta(70), "Bone7": _rotation_delta(-40)}}}
    link, _prepared = publish_link(tmp_path / "ws", mesh2, original_data=raw, extras={"test_poses": poses})
    facts = run_driver(tmp_path / "blender", None, [
        {"do": "pose", "name": "Arms Raised"}, {"do": "select_part", "edit_mode": True}, {"do": "pose_state"},
        {"do": "send", "route": "edit"}, {"do": "pose_state"},
    ], link_root=link.root, link_id=link.link_id)
    before, after = facts["pose_states"]
    assert facts["posed"][0] >= 1 and before["posed_bones"] >= 1 and before["pose"] == "Arms Raised"
    # Send exported at Rest and gave the artist back their pose, selection and mode.
    assert after == before and after["mode"] == "EDIT_MESH" and after["pose_position"] == "POSE"
    link.poll()
    staged = stage_return(link.root, link.private_root, link.return_waiting, link.package)
    assert _rebuild(tmp_path, raw, staged) == raw


def test_blender_first_pull_rig_then_send_to_create_new_item(tmp_path):
    blender_executable()
    from cdmw.modding.scene_gltf_import import import_gltf
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub
    from tests.test_blender_bridge_blender import _cloth_mesh

    _raw, body = _cloth_mesh()
    hub = BlenderBridgeHub(tmp_path / "ws", resolve_body=lambda target: (body, body.interchange_skeleton)
                           if target == "Kliff 1_phm" else "Not loaded.")
    process, report = start_driver(tmp_path / "blender", [
        {"do": "pull_rig", "target": "Damiane 2_phw", "timeout": 30},
        {"do": "pull_rig", "target": "Kliff 1_phm", "timeout": 60},
        {"do": "collections"},
        {"do": "make_user_model", "bone": "Bone3"},
        {"do": "check", "route": "new_item"},
        {"do": "send", "route": "new_item"},
        {"do": "wait_result", "timeout": 60},
    ], link_root=hub.link.root, link_id=hub.link.link_id)
    events = []
    try:
        deadline = time.monotonic() + 150
        while time.monotonic() < deadline and process.poll() is None:
            for event in hub.poll():
                events.append(event)
                if event["kind"] == "new_item_ready":
                    staged = Path(event["path"])
                    assert hub.link.private_root in staged.parents
                    imported = import_gltf(staged, preserve_authoring=True).mesh
                    assert imported.submeshes and imported.submeshes[0].bone_weights
                    hub.complete_new_item(accepted=True)
            time.sleep(0.2)
        assert process.wait(timeout=30) == 0, report.read_text() if report.is_file() else "no report"
    finally:
        if process.poll() is None:
            process.kill()  # only the Blender this test started
        hub.close()
    facts = json.loads(report.read_text())
    assert facts["rigs"][0]["error"] == "Not loaded."
    assert facts["rigs"][1]["rig"]["target"] == "Kliff 1_phm"
    collections = facts["collections"]
    assert collections["CDMW Rig"]["objects"] and collections["CDMW Reference"]["hide_select"]
    assert not facts["checks"][0]["blocked"], facts["checks"][0]
    assert facts["result"]["outcome"] == "applied"
    assert [e["kind"] for e in events if e["kind"] in {"rig_refused", "rig_sent", "new_item_ready"}] == [
        "rig_refused", "rig_sent", "new_item_ready"]


def test_all_six_built_in_poses_move_the_rig_and_send_still_exports_rest(tmp_path):
    """Sampled clips where the archive ships them, procedural for the rest; byte-identical after each."""
    blender_executable()
    from cdmw.modding.mesh_pac_builder import _pack_pac_normal
    from cdmw.modding.mesh_parser import parse_pac
    from cdmw.modding.skeleton_parser import parse_pab
    from cdmw.services.blender_bridge.poses import POSE_NAMES
    from cdmw.services.blender_bridge.returns import stage_return
    from tests.test_blender_bridge_blender import _rebuild
    from tests.test_blender_bridge_bodies import RIG, _archive, _body_pac, pab_bytes

    bodies, _index = _archive(tmp_path)
    raw = bytearray(_body_pac())
    for offset in parse_pac(bytes(raw), "body.pac").submeshes[0].source_vertex_offsets:
        word = struct.unpack_from("<I", raw, offset + 16)[0]
        struct.pack_into("<I", raw, offset + 16, _pack_pac_normal((0, 0, 1), word))
    raw = bytes(raw)
    skeleton = parse_pab(pab_bytes(RIG), "character/model/1_pc/1_phm/phm_01.pab")
    skeleton.path = "character/model/1_pc/1_phm/phm_01.pab"
    mesh = parse_pac(raw, "cloth.pac")
    mesh._cdmw_original_data = raw
    mesh.interchange_skeleton = skeleton
    poses = bodies.pose_source()(skeleton).payload()
    assert poses["order"] == list(POSE_NAMES)
    link, _prepared = publish_link(tmp_path / "ws", mesh, original_data=raw, extras={"test_poses": poses})
    actions = []
    for name in POSE_NAMES[1:]:
        actions += [{"do": "pose", "name": name}, {"do": "pose_state"}]
    actions += [{"do": "pose", "name": "Rest"}, {"do": "pose_state"},
                {"do": "pose", "name": "Crouch"}, {"do": "send", "route": "edit"}, {"do": "pose_state"}]
    facts = run_driver(tmp_path / "blender", None, actions, link_root=link.root, link_id=link.link_id)
    states = facts["pose_states"]
    for name, state, moved in zip(POSE_NAMES[1:], states, facts["posed"]):
        assert state["pose"] == name and moved >= 1 and state["posed_bones"] >= 1, (name, state)
    rest = states[len(POSE_NAMES) - 1]
    assert rest["pose"] == "Rest" and rest["posed_bones"] == 0
    assert states[-1]["pose"] == "Crouch" and states[-1]["posed_bones"] >= 1
    link.poll()
    staged = stage_return(link.root, link.private_root, link.return_waiting, link.package)
    assert _rebuild(tmp_path, raw, staged) == raw


def test_blender_pulls_a_character_rig_through_the_archive_resolver(tmp_path):
    blender_executable()
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub
    from tests.test_blender_bridge_bodies import _archive

    bodies, _index = _archive(tmp_path)
    bodies._dmm_library = lambda: None
    hub = BlenderBridgeHub(tmp_path / "ws", resolve_body=bodies.resolve, list_targets=bodies.targets)
    process, report = start_driver(tmp_path / "blender", [
        {"do": "pull_rig", "target": "Damiane 2_phw", "timeout": 60}, {"do": "collections"},
    ], link_root=hub.link.root, link_id=hub.link.link_id)
    try:
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline and process.poll() is None:
            hub.poll()
            time.sleep(0.2)
        assert process.wait(timeout=30) == 0, report.read_text() if report.is_file() else "no report"
    finally:
        if process.poll() is None:
            process.kill()  # only the Blender this test started
        hub.close()
    facts = json.loads(report.read_text())
    assert facts["rigs"][0]["rig"]["target"] == "Damiane 2_phw" and facts["rigs"][0]["error"] == ""
    assert len(facts["rigs"][0]["rig"]["bones"]) == 8
    assert facts["collections"]["CDMW Rig"]["objects"] and facts["collections"]["CDMW Reference"]["hide_select"]
